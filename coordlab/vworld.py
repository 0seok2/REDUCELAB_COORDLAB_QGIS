"""패널 [VWorld] 탭: VWorld 주제도 전체 목록(약 200종) 검색 → 지도 이미지(타일) 또는 지금 화면 도형 · 속성 레이어
VWorld 키는 좌표랩 서버가 갖고 있어 서버를 거쳐 받음 (사용자 키 · 로그인 필요 없음)"""
import json
import os
import tempfile

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QLabel, QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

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
                         else '지금 지도 화면 안의 도형을 속성과 함께 레이어로 받아요 (레이어마다 1,000개까지 · 화면 가로세로 약 50 km 안)')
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
        cv = self.iface.mapCanvas()
        r = QgsCoordinateTransform(cv.mapSettings().destinationCrs(), WGS, QgsProject.instance()).transformBoundingBox(cv.extent())
        if r.width() > 0.5 or r.height() > 0.5:
            self.msg.setText('화면이 너무 넓어요 · 더 확대한 뒤 다시 눌러 주세요 (가로세로 약 50 km 안)')
            return
        self.go.setEnabled(False)
        self.msg.setText(f'{len(sel)}개 받는 중 …')
        left = list(sel)

        def one():
            if not left:
                self.go.setEnabled(True)
                return
            name, title = left.pop(0)
            bbox = f'{r.xMinimum():.6f},{r.yMinimum():.6f},{r.xMaximum():.6f},{r.yMaximum():.6f}'
            api.call_async(f'/api/vw/features?layers={name}&bbox={bbox}', None, lambda d, e: done(d, e, name, title))

        def done(data, err, name, title):
            if err:
                self.msg.setText(f'{title}: {err}')
            else:
                fs = data.get('features') or []
                path = os.path.join(tempfile.mkdtemp(prefix='coordlab_vw_'), f'{name}.geojson')
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False)
                lay = QgsVectorLayer(path, title, 'ogr')
                if lay.isValid():
                    QgsProject.instance().addMapLayer(lay, False)
                    self.group().insertLayer(0, lay)
                self.msg.setText(f'{title}: {len(fs):,}개' + (' · 1,000개에서 잘렸어요 — 더 확대해서 받아 주세요' if len(fs) >= 1000 else ''))
            one()
        one()
