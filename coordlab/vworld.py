"""패널 [VWorld] 탭: VWorld 주제도 전체 목록(약 200종) 검색 → 지도 이미지(타일) 또는 지금 화면 도형 · 속성 레이어
VWorld 키는 좌표랩 서버가 갖고 있어 서버를 거쳐 받음 (사용자 키 · 로그인 필요 없음)"""
import json
import os
import tempfile

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.PyQt.QtCore import Qt
from osgeo import ogr
from qgis.PyQt.QtWidgets import QComboBox, QLabel, QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from . import api
from .biz import seg

WGS = QgsCoordinateReferenceSystem('EPSG:4326')
GROUP = 'VWorld 주제도'


class VwTab(QWidget):
    def __init__(self, iface):
        super().__init__()
        self.iface, self.rows = iface, None
        v = QVBoxLayout(self)
        self.q = QLineEdit()
        self.q.setPlaceholderText('레이어 이름 검색 (용도, 개발제한, 문화재 …)')
        self.q.setClearButtonEnabled(True)
        self.q.textChanged.connect(self.fill)
        v.addWidget(self.q)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(240)
        self.tree.itemChanged.connect(lambda *_: self.count())
        v.addWidget(self.tree, 1)
        box, self.how = seg(['지도 이미지', '도형 · 속성'], 'vwhow')
        v.addWidget(box)
        self.tip = QLabel()
        self.tip.setWordWrap(True)
        self.tip.setStyleSheet('color:#6e7681')
        v.addWidget(self.tip)
        self.area = QComboBox()   # 도형 · 속성: 받을 범위 (지금 화면 · 시군구)
        self.area.setToolTip('넓으면 시군구 하나씩 나눠 받으면 빨라요 · 지도를 옮기면 목록이 바뀜')
        v.addWidget(self.area)
        self.sgg = None
        self.regions()
        iface.mapCanvas().extentsChanged.connect(self.regions)
        api.call_async('/data/sgg.geojson', None, self.got_sgg)   # 시군구 경계 (한 번만)
        self.how.buttonClicked.connect(lambda *_: self.count())
        self.go = QPushButton('지도에 추가')
        self.go.setObjectName('primary')
        self.go.clicked.connect(self.add)
        v.addWidget(self.go)
        self.msg = QLabel('목록 받는 중 …')
        self.msg.setWordWrap(True)
        v.addWidget(self.msg)
        api.call_async('/api/vw/layers', None, self.got)

    def got(self, data, err):
        if err:
            self.msg.setText(f'목록을 받지 못했어요: {err}')
            return
        self.rows = data.get('layers') or []
        self.msg.setText(f'VWorld 주제도 {len(self.rows)}종 · 자료: 공간정보 오픈플랫폼(VWorld)')
        self.fill()

    def picked(self):
        out, it = [], self.tree.invisibleRootItem()
        for i in range(it.childCount()):
            g = it.child(i)
            out += [g.child(j).data(0, Qt.UserRole) for j in range(g.childCount()) if g.child(j).checkState(0) == Qt.Checked]
        return out

    def fill(self):
        if self.rows is None:
            return
        keep, q = {r[0] for r in self.picked()}, self.q.text().strip()
        self.tree.blockSignals(True)
        self.tree.clear()
        groups = {}
        by_title = any(q in r[1] for r in self.rows)   # 이름에서 먼저 찾고, 없을 때만 묶음 이름으로
        for name, title, grp in self.rows:
            if q and q not in (title if by_title else grp):
                continue
            g = groups.get(grp)
            if g is None:
                g = groups[grp] = QTreeWidgetItem(self.tree, [grp])
                g.setFlags(g.flags() & ~Qt.ItemIsUserCheckable)
            it = QTreeWidgetItem(g, [title])
            it.setData(0, Qt.UserRole, (name, title))
            it.setToolTip(0, name)
            it.setCheckState(0, Qt.Checked if name in keep else Qt.Unchecked)
        for g in groups.values():
            g.setText(0, f'{g.text(0)}  ({g.childCount()})')
            g.setExpanded(bool(q) or g.text(0).startswith('용도지역'))
        self.tree.blockSignals(False)
        self.count()

    def count(self):
        n, img = len(self.picked()), self.how.checkedId() == 0
        self.tip.setText('넓은 범위를 빠르게 보기 · 축척을 키우면(1:2만 정도) 그려져요' if img
                         else '고른 범위의 도형을 속성과 함께 레이어로 받아요 · 넓으면 시군구별로 나눠 받으면 빨라요 (시군구는 경계에 걸친 것만)')
        self.area.setVisible(not img)
        self.go.setText(f'고른 {n}개 지도에 추가' if n else '지도에 추가')
        self.go.setEnabled(n > 0)

    def group(self):
        root = QgsProject.instance().layerTreeRoot()
        return root.findGroup(GROUP) or root.insertGroup(0, GROUP)

    def add(self):
        sel = self.picked()
        if self.how.checkedId() == 0:
            for name, title in sel:
                url = f'{api.SITE}/api/vw/tile/{name}/{{z}}/{{x}}/{{y}}.png'
                lay = QgsRasterLayer(f'type=xyz&url={url}&zmin=6&zmax=19&referer={api.SITE}/', title, 'wms')   # 좌표랩 서버는 출처(referer) 없는 요청을 막음
                if lay.isValid():
                    QgsProject.instance().addMapLayer(lay, False)
                    self.group().insertLayer(0, lay)
            self.msg.setText(f'{len(sel)}개를 지도 이미지로 추가했어요 · [{GROUP}] 그룹')
            return
        if self.area.currentData() is None:
            self.msg.setText('범위를 골라 주세요')
            return
        jobs = self.area.currentData()   # [(지역 이름, (서, 남, 동, 북), 도형 · 화면이면 None)]
        self.go.setEnabled(False)
        left = [(name, title, rg) for rg in jobs for name, title in sel]
        total = len(left)

        def one():
            if not left:
                self.go.setEnabled(True)
                return
            name, title, (rn, bb, geo) = left.pop(0)
            k = total - len(left)
            fetch(name, bb, lambda fs, err: done(fs, err, name, title, rn, geo, k),
                  lambda d, n: self.msg.setText(f'{k} / {total} · {title} · {rn} 받는 중 {d} / {n}'))

        def done(fs, err, name, title, rn, geo, k):
            if err:
                self.msg.setText(f'{title} · {rn}: {err}')
            else:
                if geo is not None:   # 시군구 사각형으로 받은 것 중 실제 시군구 경계에 걸친 것만
                    g = ogr.CreateGeometryFromJson(json.dumps(geo))
                    fs = [f for f in fs if f.get('geometry') and g.Intersects(ogr.CreateGeometryFromJson(json.dumps(f['geometry'])))]
                path = os.path.join(tempfile.mkdtemp(prefix='coordlab_vw_'), f'{name}.geojson')
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump({'type': 'FeatureCollection', 'features': fs}, f, ensure_ascii=False)
                lay = QgsVectorLayer(path, f'{title} · {rn}', 'ogr')
                if lay.isValid():
                    QgsProject.instance().addMapLayer(lay, False)
                    self.group().insertLayer(0, lay)
                self.msg.setText(f'{k} / {total} · {title} · {rn}: {len(fs):,}개')
            one()
        one()

    def got_sgg(self, data, err):
        if err:
            return
        self.sgg = []
        for f in data.get('features') or []:
            xs, ys = [], []

            def walk(c):
                if isinstance(c[0], (int, float)):
                    xs.append(c[0])
                    ys.append(c[1])
                else:
                    for x in c:
                        walk(x)
            walk(f['geometry']['coordinates'])
            p = f['properties']
            self.sgg.append((f"{p['sidonm']} {p['sggnm']}", (min(xs), min(ys), max(xs), max(ys)), f['geometry']))
        self.regions()

    def regions(self):
        """범위 칸: 지금 화면 · 화면에 걸친 시군구 모두(하나씩 나눠) · 시군구 하나씩"""
        cv = self.iface.mapCanvas()
        r = QgsCoordinateTransform(cv.mapSettings().destinationCrs(), WGS, QgsProject.instance()).transformBoundingBox(cv.extent())
        vb = (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum())
        hit = [g for g in self.sgg or [] if g[1][0] < vb[2] and g[1][2] > vb[0] and g[1][1] < vb[3] and g[1][3] > vb[1]][:40]
        reg = lambda g: (g[0].split(' ', 1)[-1], g[1], g[2])
        keep = self.area.currentText()
        self.area.blockSignals(True)
        self.area.clear()
        self.area.addItem('지금 화면', [('화면', vb, None)])
        if len(hit) > 1:
            self.area.addItem(f'화면에 걸친 시군구 {len(hit)}곳 · 하나씩 나눠 받기', [reg(g) for g in hit])
        for g in hit:
            self.area.addItem(g[0], [reg(g)])
        self.area.setCurrentIndex(max(0, self.area.findText(keep)))
        self.area.blockSignals(False)


def fetch(name, bb, done, prog):
    """bb(서, 남, 동, 북) 안 도형 전부: 서버는 0.5° · VWorld 는 1,000개까지라 넘치는 칸은 넷으로 나눠 다시 (동시에 4개)"""
    st = {'calls': 0, 'done': 0, 'run': 0, 'err': None, 'q': [], 'out': {}, 'end': False}

    def cell(b, d):
        st['calls'] += 1
        if st['calls'] > 400:
            st['err'] = '범위가 너무 넓어요 · 시군구 하나씩 받아 주세요'
        st['q'].append((b, d))
        pump()

    def pump():
        while st['q'] and st['run'] < 4 and not st['err']:
            b, d = st['q'].pop(0)
            st['run'] += 1
            api.call_async(f'/api/vw/features?layers={name}&bbox={b[0]:.6f},{b[1]:.6f},{b[2]:.6f},{b[3]:.6f}', None, lambda data, err, b=b, d=d: got(b, d, data, err))
        if not st['run'] and (st['err'] or not st['q']) and not st['end']:
            st['end'] = True
            done(list(st['out'].values()), st['err'])

    def got(b, d, data, err):
        st['run'] -= 1
        st['done'] += 1
        fs = (data or {}).get('features') or []
        if err:
            st['err'] = st['err'] or err
        elif len(fs) >= 1000 and d < 7:
            mx, my = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            for c in ((b[0], b[1], mx, my), (mx, b[1], b[2], my), (b[0], my, mx, b[3]), (mx, my, b[2], b[3])):
                cell(c, d + 1)
        else:
            for f in fs:
                st['out'].setdefault(f.get('id') or json.dumps(f.get('properties'), sort_keys=True), f)
        prog(st['done'], st['calls'])
        pump()

    w, s, e, n = bb
    x = w
    while x < e:
        y = s
        while y < n:
            cell((x, y, min(e, x + .5), min(n, y + .5)), 0)
            y += .5
        x += .5
