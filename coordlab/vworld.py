"""패널 [VWorld] 탭: 시도 · 시군구를 고르고 VWorld 주제도(약 200종)를 [추가] → 그 지역 도형을 속성 레이어로 받아 그 지역으로 이동
VWorld 키는 좌표랩 서버가 갖고 있어 서버를 거쳐 받음 (사용자 키 · 로그인 필요 없음)"""
import json
import os
import tempfile
import time

from osgeo import ogr
from qgis.core import (Qgis, QgsCsException, QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFillSymbol, QgsProject,
                       QgsRectangle, QgsRendererCategory, QgsVectorLayer, QgsWkbTypes)
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem,
                                 QVBoxLayout, QWidget)

from . import api

WGS = QgsCoordinateReferenceSystem('EPSG:4326')
GROUP = 'VWorld 주제도'
# 용도지역 · 관리 · 농림 · 보전: 세부 이름(uname)에 들어 있는 말 → 색 (웹 좌표랩과 같음)
USE = [('전용주거', '#fff3a0'), ('제1종일반주거', '#ffe066'), ('제2종일반주거', '#fcc419'), ('제3종일반주거', '#f59f00'), ('준주거', '#e8590c'),
       ('중심상업', '#c92a2a'), ('일반상업', '#f03e3e'), ('근린상업', '#ff8787'), ('유통상업', '#d6336c'), ('전용공업', '#5f3dc4'), ('일반공업', '#7950f2'),
       ('준공업', '#b197fc'), ('보전녹지', '#2b8a3e'), ('생산녹지', '#69db7c'), ('자연녹지', '#a9e34b'), ('보전관리', '#5c940d'), ('생산관리', '#94d82d'),
       ('계획관리', '#d8f5a2'), ('농림', '#c3d69b'), ('자연환경보전', '#087f5b')]
BTN = ('QPushButton{padding:2px 12px;border-radius:6px;font-weight:600;background:#1d5fbf;color:#fff;border:1px solid #1d5fbf}'
       'QPushButton[off="true"]{background:#fff;color:#1d5fbf}QPushButton:disabled{background:#eef0f2;color:#8a929c;border-color:#d5dae1}')


def use_of(v):
    """세부 용도 이름 → (순서, 색) · 모르는 이름은 맨 뒤 회색"""
    k = str(v or '').replace(' ', '')
    return next(((i, c) for i, (w, c) in enumerate(USE) if w in k), (len(USE), '#bdbdbd'))


class VwTab(QWidget):
    def __init__(self, iface):
        super().__init__()
        self.iface, self.rows, self.sgg = iface, None, None
        self.made = {}   # (레이어 코드, 지역 이름) → QGIS 레이어 id
        self.jobs, self.cur, self.st = [], None, None   # 받을 차례 · 지금 받는 것 · 그 받기 상태
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self.sd, self.sg = QComboBox(), QComboBox()
        for c in (self.sd, self.sg):
            row.addWidget(c, 1)
        v.addLayout(row)
        self.sd.currentIndexChanged.connect(self.fill_sg)
        self.sg.currentIndexChanged.connect(self.fill)
        self.tip = QLabel()
        self.tip.setWordWrap(True)
        self.tip.setStyleSheet('color:#6e7681')
        v.addWidget(self.tip)
        self.q = QLineEdit()
        self.q.setPlaceholderText('레이어 이름 검색 (용도, 개발제한, 문화재 …)')
        self.q.setClearButtonEnabled(True)
        self.q.textChanged.connect(self.fill)
        v.addWidget(self.q)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.setMinimumHeight(240)
        v.addWidget(self.tree, 1)
        self.bar_w = QWidget()   # 받는 중: 이름 · 지역 · 진행 막대 · 걸린 시간 · 취소
        b = QVBoxLayout(self.bar_w)
        b.setContentsMargins(0, 4, 0, 0)
        top = QHBoxLayout()
        self.now = QLabel()
        self.now.setWordWrap(True)
        top.addWidget(self.now, 1)
        stop = QPushButton('취소')
        stop.clicked.connect(self.cancel)
        top.addWidget(stop)
        b.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        b.addWidget(self.bar)
        self.bar_w.hide()
        v.addWidget(self.bar_w)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.show_now)
        self.msg = QLabel('목록 받는 중 …')
        self.msg.setWordWrap(True)
        v.addWidget(self.msg)
        QgsProject.instance().layersRemoved.connect(self.fill)   # 레이어를 지우면 [추가]로 돌아감 · 플러그인을 끌 때 unload() 에서 끊음
        api.call_async('/api/vw/layers', None, self.got)
        api.call_async('/data/sgg.geojson', None, self.got_sgg)   # 시군구 경계 (한 번만)

    # ---- 지역
    def got_sgg(self, data, err):
        if err:
            self.tip.setText(f'시군구 경계를 받지 못했어요: {err}')
            return
        self.sgg = []
        for f in data.get('features') or []:
            g = ogr.CreateGeometryFromJson(json.dumps(f['geometry']))
            w, e, s, n = g.GetEnvelope()
            p = f['properties']
            self.sgg.append({'sd': p['sidonm'], 'sdc': str(p.get('sidocd', '')), 'sg': p['sggnm'], 'bb': (w, s, e, n), 'g': g})
        self.sd.blockSignals(True)
        self.sd.addItem('시도 고르기', None)
        for _, nm in sorted({(x['sdc'], x['sd']) for x in self.sgg}):
            self.sd.addItem(nm, nm)
        here = self.at_center()   # 처음에는 지도 가운데 지역
        if here:
            self.sd.setCurrentIndex(self.sd.findData(here['sd']))
        self.sd.blockSignals(False)
        self.fill_sg(sg=here and here['sg'])

    def unload(self):
        try:
            QgsProject.instance().layersRemoved.disconnect(self.fill)
        except TypeError:
            pass

    def at_center(self):
        cv = self.iface.mapCanvas()
        try:
            c = QgsCoordinateTransform(cv.mapSettings().destinationCrs(), WGS, QgsProject.instance()).transform(cv.extent().center())
        except QgsCsException:
            return None
        pt = ogr.CreateGeometryFromWkt(f'POINT ({c.x()} {c.y()})')
        return next((x for x in self.sgg if x['bb'][0] <= c.x() <= x['bb'][2] and x['bb'][1] <= c.y() <= x['bb'][3] and x['g'].Contains(pt)), None)

    def fill_sg(self, *_, sg=None):
        sd = self.sd.currentData()
        ls = [x['sg'] for x in self.sgg or [] if x['sd'] == sd]
        self.sg.blockSignals(True)
        self.sg.clear()
        if sd:
            self.sg.addItem(f'전체 ({len(ls)}곳)', None)
            for n in ls:
                self.sg.addItem(n, n)
            if sg:
                self.sg.setCurrentIndex(max(0, self.sg.findData(sg)))
        else:
            self.sg.addItem('-', None)
        self.sg.setEnabled(bool(sd))
        self.sg.blockSignals(False)
        self.fill()

    def region(self):
        """고른 지역 → (이름, 시군구 경계들) · 안 골랐으면 None"""
        sd, sg = self.sd.currentData(), self.sg.currentData()
        if not sd:
            return None
        return (f'{sd} {sg}' if sg else sd), [x for x in self.sgg if x['sd'] == sd and (not sg or x['sg'] == sg)]

    # ---- 목록
    def got(self, data, err):
        if err:
            self.msg.setText(f'목록을 받지 못했어요: {err}')
            return
        self.rows = data.get('layers') or []
        self.msg.setText('')
        self.fill()

    def state(self, code, rn):
        """'busy' 받는 중 · 'on' 레이어에 있음 · '' 없음"""
        if any(j[0] == code and j[2] == rn for j in ([self.cur] if self.cur else []) + self.jobs):
            return 'busy'
        lid = self.made.get((code, rn))
        return 'on' if lid and QgsProject.instance().mapLayer(lid) else ''

    def fill(self, *_):
        rg = self.region()
        self.tip.setText(f'{rg[0]} 도형을 속성과 함께 레이어로 추가해요 · 추가하면 그 지역으로 이동' if rg
                         else '시도 · 시군구를 고르면 그 지역 도형을 레이어로 추가해요')
        if self.rows is None or self.sgg is None:
            return
        q = self.q.text().strip()
        opened = {self.tree.topLevelItem(i).data(0, Qt.UserRole) for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).isExpanded()}
        first = not self.tree.topLevelItemCount()
        self.tree.clear()
        groups = {}
        by_title = any(q in r[1] for r in self.rows)   # 이름에서 먼저 찾고, 없을 때만 묶음 이름으로
        for code, title, grp in self.rows:
            if q and q not in (title if by_title else grp):
                continue
            g = groups.get(grp)
            if g is None:
                g = groups[grp] = QTreeWidgetItem(self.tree, [grp])
                g.setData(0, Qt.UserRole, grp)
            it = QTreeWidgetItem(g, [title])
            it.setToolTip(0, code)
            st = self.state(code, rg[0]) if rg else ''
            bt = QPushButton({'busy': '받는 중', 'on': '빼기'}.get(st, '추가'))
            bt.setStyleSheet(BTN)
            bt.setProperty('off', st == 'on')
            bt.setEnabled(bool(rg) and st != 'busy')
            bt.clicked.connect(lambda _, c=code, t=title: self.toggle(c, t))
            self.tree.setItemWidget(it, 1, bt)
        for grp, g in groups.items():
            g.setText(0, f'{grp}  ({g.childCount()})')
            g.setExpanded(bool(q) or grp in opened or (first and grp.startswith('용도지역')))

    def toggle(self, code, title):
        rg = self.region()
        if not rg:
            return
        lid = self.made.get((code, rg[0]))
        if lid and QgsProject.instance().mapLayer(lid):
            QgsProject.instance().removeMapLayer(lid)   # layersRemoved → 목록 다시
            return
        self.jobs.append((code, title, rg[0], rg[1]))
        self.zoom(rg[1])
        if not self.cur:
            self.next()
        self.fill()

    # ---- 받기
    def zoom(self, regs):
        """고른 지역으로 이동 → (서, 남, 동, 북)"""
        w, s = min(x['bb'][0] for x in regs), min(x['bb'][1] for x in regs)
        e, n = max(x['bb'][2] for x in regs), max(x['bb'][3] for x in regs)
        cv = self.iface.mapCanvas()
        r = QgsCoordinateTransform(WGS, cv.mapSettings().destinationCrs(), QgsProject.instance()).transformBoundingBox(QgsRectangle(w, s, e, n))
        r.scale(1.05)
        cv.setExtent(r)
        cv.refresh()
        return w, s, e, n

    def next(self):
        if not self.jobs:
            self.cur = None
            self.bar_w.hide()
            self.clock.stop()
            return
        cur = self.cur = self.jobs.pop(0)
        bb = self.zoom(cur[3])
        self.t0, self.prog = time.time(), (0, 1)
        self.bar.setRange(0, 0)   # 첫 응답 전에는 왔다 갔다 하는 막대
        self.bar_w.show()
        self.clock.start(500)
        self.show_now()
        st = fetch(cur[0], bb, lambda fs, err: self.done(cur, fs, err), self.step)
        if self.cur is cur:   # 바로 끝나 다음 것으로 넘어갔으면 그대로
            self.st = st

    def step(self, d, n):
        self.prog = (d, n)
        self.bar.setRange(0, n)
        self.bar.setValue(d)
        self.show_now()

    def show_now(self):
        if not self.cur:
            return
        d, n = self.prog
        wait = f' · 다음 {len(self.jobs)}개' if self.jobs else ''
        self.now.setText(f'<b>{self.cur[1]}</b> · {self.cur[2]} · 받는 중 {d} / {n} · {int(time.time() - self.t0)}초{wait}')

    def cancel(self):
        self.jobs.clear()
        if self.cur and self.st:
            self.st['err'] = '취소했어요'
        self.fill()

    def done(self, cur, fs, err):
        code, title, rn, regs = cur
        if err:
            self.msg.setText(f'{title} · {rn}: {err}')
        else:
            fs = [f for f in fs if f.get('geometry') and inside(f['geometry'], regs)]
            path = os.path.join(tempfile.mkdtemp(prefix='coordlab_vw_'), f'{code}.geojson')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'type': 'FeatureCollection', 'features': fs}, f, ensure_ascii=False)
            lay = QgsVectorLayer(path, f'{title} · {rn}', 'ogr')
            if lay.isValid():
                paint(lay)
                QgsProject.instance().addMapLayer(lay, False)
                root = QgsProject.instance().layerTreeRoot()
                (root.findGroup(GROUP) or root.insertGroup(0, GROUP)).insertLayer(0, lay)
                self.made[(code, rn)] = lay.id()
            text = f'{title} · {rn}: 도형 {len(fs):,}개를 [{GROUP}] 그룹에 추가했어요'
            self.msg.setText('')
            self.iface.messageBar().pushMessage('좌표랩', text, level=Qgis.Success, duration=4)
        self.cur = None
        self.next()
        self.fill()


def inside(geo, regs):
    """도형이 고른 시군구 경계 안에 있나 (첫 꼭짓점 기준 · 경계에 걸친 것은 꼭짓점이 있는 쪽)"""
    try:
        c = geo['coordinates']
        while not isinstance(c[0], (int, float)):
            c = c[0]
        x, y = c[0], c[1]
    except (KeyError, IndexError, TypeError):   # 도형 모음 · 빈 좌표
        return False
    pt = ogr.CreateGeometryFromWkt(f'POINT ({x} {y})')
    return any(r['bb'][0] <= x <= r['bb'][2] and r['bb'][1] <= y <= r['bb'][3] and r['g'].Contains(pt) for r in regs)


def paint(lay):
    """면 레이어: 세부 용도(uname)가 있으면 용도별 색 · 없으면 QGIS 기본"""
    i = lay.fields().indexOf('uname')
    if i < 0 or lay.geometryType() != QgsWkbTypes.PolygonGeometry:
        return
    cats = []
    for v in sorted(lay.uniqueValues(i), key=lambda v: (use_of(v)[0], str(v))):
        c = QColor(use_of(v)[1])
        sym = QgsFillSymbol.createSimple({'color': f'{c.red()},{c.green()},{c.blue()},190', 'outline_color': c.darker(130).name(), 'outline_width': '0.1'})
        cats.append(QgsRendererCategory(v, sym, str(v)))
    lay.setRenderer(QgsCategorizedSymbolRenderer('uname', cats))


def fetch(name, bb, done, prog):
    """bb(서, 남, 동, 북) 안 도형 전부: 서버는 0.5° · VWorld 는 1,000개까지라 넘치는 칸은 넷으로 나눠 다시 (동시에 4개)
    → 상태 dict (st['err'] 를 채우면 남은 칸을 그만 받음)"""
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
    pump()   # 범위가 비어 칸이 하나도 없으면 바로 끝냄
    return st
