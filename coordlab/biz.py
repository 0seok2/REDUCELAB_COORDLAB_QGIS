"""패널 [분석] 화면: 범위(반경 · 사각형 · 다각형 · 선택 객체) → 건물 또는 필지 + 토지 정보 → 레이어(자동) · 위치도 이미지 · 엑셀"""
import math
import os
from datetime import datetime

from qgis.core import (NULL, Qgis, QgsApplication, QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem, QgsCentroidFillSymbolLayer, QgsCoordinateTransform, QgsDistanceArea, QgsFeature,
                       QgsField, QgsFillSymbol, QgsGeometry, QgsMarkerSymbol, QgsPointXY, QgsProject, QgsRectangle, QgsRendererCategory, QgsSingleSymbolRenderer,
                       QgsTask, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractSpinBox, QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QSpinBox,
                                 QVBoxLayout, QWidget)

from . import api, xlsx

UTMK = QgsCoordinateReferenceSystem('EPSG:5179')   # 서버 건물 · 필지 좌표계 (m)
PY = 3.305785   # 1평 = ㎡
# (서버 키, 칸 이름, 숫자?, 제외 묶음 · '' = 늘 있음)
BLD = [('nm', '건물명', 0, ''), ('dong', '동', 0, ''), ('use', '용도', 0, '용도 · 구조'), ('etc', '기타용도', 0, '용도 · 구조'), ('struct', '구조', 0, '용도 · 구조'),
       ('road', '도로명주소', 0, ''), ('jibun', '지번주소', 0, ''), ('zip', '우편번호', 0, ''), ('site', '대지면적', 1, '대지 · 연면적'),
       ('area', '건축면적', 1, '대지 · 연면적'), ('gfa', '연면적', 1, '대지 · 연면적'), ('bcr', '건폐율', 1, '건폐율 · 용적률'), ('far', '용적률', 1, '건폐율 · 용적률'),
       ('h', '높이', 1, '층수 · 높이'), ('gro', '지상층', 1, '층수 · 높이'), ('und', '지하층', 1, '층수 · 높이'), ('hh', '세대수', 1, '세대 · 주차'),
       ('park', '주차', 1, '세대 · 주차'), ('appr', '사용승인일', 0, '사용승인일'), ('sn', '건물관리번호', 0, ''), ('pnu', 'PNU', 0, '')]
PCL = [('jibun', '지번', 0, ''), ('use', '지목', 0, ''), ('site', '면적', 1, ''), ('pnu', 'PNU', 0, '')]
LAND = [('use', '용도지역', 0, '용도지역'), ('zones', '지역지구', 0, '지역지구'), ('jimok', '지목', 0, '지목 · 면적'), ('area', '토지면적', 1, '지목 · 면적'),
        ('price', '공시지가', 1, '공시지가'), ('year', '기준년도', 0, '공시지가'), ('trend', '공시지가_추이', 0, '5년 추이'), ('sit', '이용상황', 0, '이용 · 도로'),
        ('road', '도로접면', 0, '이용 · 도로'), ('height', '지형높이', 0, '지형'), ('shape', '지형형상', 0, '지형'), ('owner', '소유구분', 0, '소유 구분')]
LAND_GROUPS = list(dict.fromkeys(c[3] for c in LAND))
BLD_GROUPS = list(dict.fromkeys(c[3] for c in BLD if c[3]))
MODES = [('반경', '지도에서 중심 지정'), ('사각형', '사각형 그리기'), ('다각형', '다각형 그리기'), ('선택 객체', '선택 객체로 분석')]
HINTS = ['지도를 한 번 누르면 그 자리 중심 반경으로 분석', '누른 채 끌어서 사각형 · 놓으면 분석', '클릭으로 꼭짓점 · 더블클릭(또는 오른쪽 클릭)으로 닫기 · Backspace 한 점 취소 · Esc 취소(도구 끔)',
         '지금 레이어에서 고른 폴리곤 객체 (여러 개면 합쳐서)']
TARGETS = [('건물', ('buildings',)), ('필지', ('parcels',))]   # 하나씩 (건물 + 필지는 토지 정보를 두 번 받아 느려서 뺌)
PATH = {'buildings': '/api/buildings', 'parcels': '/api/parcels'}
PAL = ['#2f6bff', '#16a34a', '#d97706', '#7c3aed', '#0891b2', '#dc2626', '#65a30d', '#db2777', '#a16207', '#475569', '#0d9488', '#9333ea']


def excluded():
    """[설정] 스위치 「필지에 토지 정보 붙이기」 · 「건물에 건축물대장 붙이기」를 끄면 그 칸 전부 뺌 → {'L:용도지역', 'B:세대 · 주차', …}"""
    out = {'L:' + g for g in LAND_GROUPS} if api.setting('bizland', 'true') == 'false' else set()
    return out | ({'B:' + g for g in BLD_GROUPS} if api.setting('bizbld', 'true') == 'false' else set())


def release(iface, tool):
    """좌표랩 지도 도구가 켜져 있으면 끄고 이동(손) 도구로 → 십자 커서가 남지 않게"""
    if tool is not None and iface.mapCanvas().mapTool() is tool:
        iface.actionPan().trigger()


def columns(kind):
    """(기본 칸들, 토지 정보 칸들) · 제외 항목 뺌 · 필지는 지목 · 면적이 이미 있음"""
    ex = excluded()
    base = [c for c in (BLD if kind == 'buildings' else PCL) if not c[3] or 'B:' + c[3] not in ex]
    land = [c for c in LAND if 'L:' + c[3] not in ex and not (kind == 'parcels' and c[3] == '지목 · 면적')]
    return base, land


def rings(g):
    """EPSG:5179 폴리곤 → 서버에 보낼 테두리들 (조각마다 1개 · 꼭짓점 1,500개 이하로 줄임)"""
    out = []
    for part in g.asGeometryCollection() if g.isMultipart() else [g]:
        if part.type() != QgsWkbTypes.PolygonGeometry or part.isEmpty():
            continue
        tol = 0.5
        while sum(len(r) for r in part.asPolygon()) > 1500:   # 서버는 꼭짓점 2,000개까지
            part, tol = part.simplify(tol), tol * 2
        ring = part.asPolygon()[0]
        if ring[0] == ring[-1]:
            ring = ring[:-1]
        out.append([[round(p.x(), 1), round(p.y(), 1)] for p in ring])
    if not out:
        raise ValueError('범위에 폴리곤이 없습니다')
    if len(out) > 20:
        raise ValueError(f'떨어진 조각 {len(out)}개 · 최대 20개 (조각마다 분석 1회)')
    return out


def text(v, num):
    if num:
        try:
            return float(v) if v not in (None, '') else None
        except (TypeError, ValueError):
            return None
    if isinstance(v, list):   # 지역지구 · 공시지가 추이
        return ' · '.join(f'{y} {p:,}' if isinstance(y, int) else str(y) for y, p in v) if v and isinstance(v[0], list) else ' · '.join(map(str, v))
    return str(v) if v not in (None, '') else ''


def fetch(kinds, rs):
    """서버에서 건물 · 필지 (범위가 여러 개면 겹친 것은 한 번) → ({kind: [항목]}, 잘림?)"""
    got, cut = {}, False
    for kind in kinds:
        items, seen = [], set()
        for area in rs:
            res = api.call(PATH[kind], {'area': area})
            cut = cut or bool(res.get('truncated'))
            for it in res.get(kind) or []:
                k = it.get('sn') or it.get('pnu') or str(it.get('geom'))[:200]
                if k not in seen:
                    seen.add(k)
                    items.append(it)
        got[kind] = items
    return got, cut


class Job(QgsTask):
    """사업지 분석을 QGIS 뒤에서 (화면이 멈추지 않게): 건물 · 필지 → 토지 정보 100필지씩 (취소 가능 · 한도를 넘으면 받은 데까지만)"""

    def __init__(self, kinds, rs, want_land, done):
        super().__init__('좌표랩 사업지 분석', QgsTask.CanCancel)
        self.kinds, self.rs, self.want, self.done = kinds, rs, want_land, done
        self.got, self.cut, self.lands, self.note, self.err, self.stage = None, False, {}, '', '', '건물 · 필지 받는 중'

    def run(self):
        try:
            self.got, self.cut = fetch(self.kinds, self.rs)
        except api.ApiError as e:
            self.err = str(e)
            return False
        pnus = list(dict.fromkeys(it.get('pnu') for k in self.kinds for it in self.got[k] if it.get('pnu'))) if self.want else []
        for s in range(0, len(pnus), 100):
            if self.isCanceled():
                self.note = f'토지 정보 {len(self.lands):,} / {len(pnus):,}필지에서 취소'
                break
            self.stage = f'토지 정보 {s:,} / {len(pnus):,}필지 받는 중'
            self.setProgress(10 + 90 * s / len(pnus))
            try:
                res = api.call('/api/land', {'pnus': pnus[s:s + 100]})
            except api.ApiError as e:
                self.note = f'토지 정보 {len(self.lands):,} / {len(pnus):,}필지만 · {e}'
                break
            for r in res.get('results') or []:
                if r and not r.get('error'):
                    self.lands[r['pnu']] = r
        return True

    def finished(self, ok):
        self.done(self, ok)


def layer(kind, items, lands, name):
    """건물 · 필지 메모리 레이어 (EPSG:5179) · 용도 · 지목 많은 순 색"""
    base, lc = columns(kind)
    lyr = QgsVectorLayer('MultiPolygon?crs=EPSG:5179', name, 'memory')
    lyr.dataProvider().addAttributes([QgsField(c[1], QVariant.Double if c[2] else QVariant.String) for c in base + lc])
    lyr.updateFields()
    fs = []
    for it in items:
        rr = [[QgsPointXY(g[i], g[i + 1]) for i in range(0, len(g) - 1, 2)] for g in it.get('geom') or []]
        if not rr or len(rr[0]) < 3:
            continue
        g = QgsGeometry.fromPolygonXY(rr)
        if not g.isGeosValid():
            g = g.makeValid().convertToType(QgsWkbTypes.PolygonGeometry, True) or QgsGeometry()
        if g.isEmpty():
            continue
        g.convertToMultiType()
        lr = lands.get(it.get('pnu')) or {}
        f = QgsFeature(lyr.fields())
        f.setGeometry(g)
        f.setAttributes([text(it.get(c[0]), c[2]) for c in base] + [text(lr.get(c[0]), c[2]) for c in lc])
        fs.append(f)
    lyr.dataProvider().addFeatures(fs)
    lyr.updateExtents()
    fld = '용도' if kind == 'buildings' and lyr.fields().indexOf('용도') >= 0 else '지목' if lyr.fields().indexOf('지목') >= 0 else None
    if fld:
        cnt = {}
        for f in lyr.getFeatures():
            cnt[f[fld]] = cnt.get(f[fld], 0) + 1
        cats = []
        for i, v in enumerate(sorted(cnt, key=lambda v: -cnt[v])):
            c = PAL[i] if i < len(PAL) else '#94a3b8'
            sym = QgsFillSymbol.createSimple({'color': ','.join(str(int(c[j:j + 2], 16)) for j in (1, 3, 5)) + ',150', 'outline_color': c, 'outline_width': '0.3'})
            cats.append(QgsRendererCategory(v, sym, f'{v} ({cnt[v]:,})'))
        lyr.setRenderer(QgsCategorizedSymbolRenderer(fld, cats))
    return lyr


def outline(g, name, center=False):
    """「범위」 레이어: 보라 점선 테두리 (반경이면 가운데 + 표시) · 분석 중에도 지도에 남음"""
    lyr = QgsVectorLayer('MultiPolygon?crs=EPSG:5179', name, 'memory')
    lyr.dataProvider().addAttributes([QgsField('면적_㎡', QVariant.Double), QgsField('면적_평', QVariant.Double)])
    lyr.updateFields()
    f = QgsFeature(lyr.fields())
    g = QgsGeometry(g)
    g.convertToMultiType()
    f.setGeometry(g)
    f.setAttributes([round(g.area(), 1), round(g.area() / PY, 1)])
    lyr.dataProvider().addFeatures([f])
    lyr.updateExtents()
    sym = QgsFillSymbol.createSimple({'color': '109,40,217,22', 'outline_color': '#6d28d9', 'outline_width': '0.8', 'outline_style': 'dash'})
    if center:
        mark = QgsCentroidFillSymbolLayer()
        mark.setSubSymbol(QgsMarkerSymbol.createSimple({'name': 'cross', 'color': '#6d28d9', 'outline_color': '#6d28d9', 'outline_width': '0.7', 'size': '5'}))
        sym.appendSymbolLayer(mark)
    lyr.setRenderer(QgsSingleSymbolRenderer(sym))
    return lyr


def cell(v):
    return None if v is None or v == NULL else v


def save_xlsx(path, layers, lands):
    """시트: 범위 레이어 빼고 레이어마다 1개 + 요약(용도지역별 필지 수 · 면적 · 평균 공시지가)"""
    sheets = []
    for lyr in layers:
        names = lyr.fields().names()
        num = {n: ('#,##0' if n in ('공시지가', '세대수', '주차', '지상층', '지하층') else '#,##0.0') for n in names
               if lyr.fields().field(n).type() == QVariant.Double}
        sheets.append((lyr.name().split(' · ')[-1], names, [[cell(v) for v in f.attributes()] for f in lyr.getFeatures()], [num.get(n) for n in names]))
    grp = {}
    for r in lands.values():
        g = grp.setdefault(r.get('use') or '(없음)', [0, 0.0, []])
        g[0] += 1
        g[1] += r.get('area') or 0
        if r.get('price'):
            g[2].append(r['price'])
    if grp:
        summ = [[k, g[0], round(g[1], 1), round(sum(g[2]) / len(g[2])) if g[2] else None] for k, g in sorted(grp.items(), key=lambda kv: -kv[1][0])]
        sheets.append(('요약', ['용도지역', '필지 수', '면적 합_㎡', '평균 공시지가'], summ, [None, '#,##0', '#,##0.0', '#,##0']))
    xlsx.write(path, sheets)


class Draw(QgsMapTool):
    """반경: 클릭 · 사각형: 누른 채 끌기 · 다각형: 클릭 꼭짓점 · 더블클릭 / 오른쪽 클릭 닫기 · Backspace 한 점 취소 · Esc 취소"""

    def __init__(self, canvas, mode, done, say, release):
        super().__init__(canvas)
        self.mode, self.done, self.say, self.release = mode, done, say, release
        self.pts, self.start, self.closed = [], None, False
        self.rb = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        self.rb.setColor(QColor(109, 40, 217, 40))
        self.rb.setStrokeColor(QColor('#6d28d9'))
        self.rb.setWidth(2)
        self.da = QgsDistanceArea()
        self.da.setSourceCrs(canvas.mapSettings().destinationCrs(), QgsProject.instance().transformContext())
        self.da.setEllipsoid('WGS84')
        self.setCursor(Qt.CrossCursor)

    def show(self, g):
        self.rb.setToGeometry(g)
        a = self.da.measureArea(g) if g and not g.isEmpty() else 0
        self.say(f'{a:,.0f}㎡ ({a / PY:,.0f}평)' if a else '')

    def canvasPressEvent(self, e):
        if self.mode == 1 and e.button() == Qt.LeftButton:
            self.start = self.toMapCoordinates(e.pos())

    def canvasMoveEvent(self, e):
        p = self.toMapCoordinates(e.pos())
        if self.mode == 1 and self.start:
            self.show(QgsGeometry.fromRect(QgsRectangle(self.start, p)))
        elif self.mode == 2 and self.pts:
            self.show(QgsGeometry.fromPolygonXY([self.pts + [p]]) if len(self.pts) > 1 else QgsGeometry.fromPolylineXY(self.pts + [p]))

    def canvasReleaseEvent(self, e):
        p = self.toMapCoordinates(e.pos())
        if self.mode == 0 and e.button() == Qt.LeftButton:
            return self.finish(QgsGeometry.fromPointXY(p))
        if self.mode == 1 and self.start:
            r, self.start = QgsRectangle(self.start, p), None
            if r.width() and r.height():
                self.finish(QgsGeometry.fromRect(r))
        elif self.mode == 2:
            if self.closed:   # 더블클릭 뒤 따라오는 놓기
                self.closed = False
                return
            if e.button() == Qt.RightButton:
                return self.close()
            if not self.pts or self.pts[-1] != p:
                self.pts.append(p)

    def canvasDoubleClickEvent(self, e):
        if self.mode == 2:
            self.closed = True
            self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:   # 그리던 것 지우고 도구도 끔 (손 커서로)
            self.pts, self.start = [], None
            self.rb.reset(QgsWkbTypes.PolygonGeometry)
            self.say('')
            self.release()
        elif e.key() == Qt.Key_Backspace and self.pts:
            self.pts.pop()
            self.show(QgsGeometry.fromPolygonXY([self.pts]) if len(self.pts) > 2 else QgsGeometry())

    def close(self):
        pts = [p for i, p in enumerate(self.pts) if i == 0 or p != self.pts[i - 1]]
        if len(pts) >= 3:
            self.finish(QgsGeometry.fromPolygonXY([pts]))

    def finish(self, g):
        self.pts, self.start = [], None
        self.rb.reset(QgsWkbTypes.PolygonGeometry)
        self.say('')
        self.release()   # 다 그리면 손 커서로
        self.done(g)

    def deactivate(self):
        self.rb.reset(QgsWkbTypes.PolygonGeometry)
        super().deactivate()


def seg(names, key=None, default=0):
    """분절 버튼 (회색 판 안에서 하나만 흰색) → (판, 버튼 묶음) · key 가 있으면 고른 번호를 설정에 저장"""
    box, grp = QFrame(), QButtonGroup()
    box.setObjectName('seg')
    row = QHBoxLayout(box)
    row.setContentsMargins(3, 3, 3, 3)
    row.setSpacing(2)
    for i, n in enumerate(names):
        b = QPushButton(n)
        b.setCheckable(True)
        b.setChecked(i == (int(api.setting(key, default)) if key else default))
        grp.addButton(b, i)
        row.addWidget(b)
    box.grp = grp   # 버튼 묶음이 지워지지 않게
    if key:
        grp.buttonClicked.connect(lambda *_: api.set_setting(key, grp.checkedId()))
    return box, grp


class Radius(QWidget):
    """반경 칸: 자주 쓰는 값 버튼 + 직접 입력 (m) · key 설정에 바로 저장 · value() · valueChanged 는 숫자칸 그대로"""

    def __init__(self, key, lo, hi, presets=(100, 300, 500, 1000)):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.box = QSpinBox()
        self.box.setObjectName('num')
        self.box.setRange(lo, hi)
        self.box.setSuffix(' m')
        self.box.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.box.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.box.setFixedWidth(70)
        self.box.setValue(int(api.setting(key, 300)))
        self.box.setToolTip(f'{lo:,} ~ {hi:,} m · 직접 입력')
        self.chips = []
        for x in presets:
            b = QPushButton(f'{x:,}')
            b.setObjectName('rchip')
            b.setCheckable(True)
            b.clicked.connect(lambda _, x=x: self.box.setValue(x))
            h.addWidget(b, 1)
            self.chips.append((b, x))
        h.addWidget(self.box)
        self.box.valueChanged.connect(lambda x: (api.set_setting(key, x), self.mark()))
        self.valueChanged, self.value = self.box.valueChanged, self.box.value
        self.mark()

    def mark(self):
        for b, x in self.chips:
            b.setChecked(x == self.box.value())


class BizTab(QWidget):
    def __init__(self, iface, logged_in):
        super().__init__()
        self.iface, self.logged_in = iface, logged_in
        self.tool, self.res, self.job, self.n = None, None, None, 0
        self.after = lambda: None   # 분석이 끝나면 (패널이 사용량을 다시 물음)
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 6, 4, 4)
        v.addWidget(self.lbl('범위'))
        row, self.mode = seg([m[0] for m in MODES], 'bizmode')
        self.mode.buttonClicked.connect(lambda *_: self.sync())
        v.addWidget(row)
        h = QHBoxLayout()
        self.radius = Radius('bizr', 10, 3000)
        self.rlab = QLabel('반경')
        h.addWidget(self.rlab)
        h.addWidget(self.radius, 1)
        v.addLayout(h)
        self.hint = QLabel()
        self.hint.setObjectName('hint')
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)
        v.addWidget(self.lbl('대상'))
        row, self.target = seg([t[0] for t in TARGETS], 'bizkind')
        v.addWidget(row)
        x = QLabel('하나씩 분석해요 (분석 1회). 둘 다 필요하면 한 번 더 누르세요')
        x.setObjectName('hint')
        x.setWordWrap(True)
        v.addWidget(x)
        self.go = QPushButton()
        self.go.setObjectName('primary')
        self.go.clicked.connect(self.start)
        v.addWidget(self.go)
        self.prog = QFrame()   # 분석 중: 단계 · 막대 · [취소]
        self.prog.setObjectName('cardf')
        pv = QVBoxLayout(self.prog)
        h = QHBoxLayout()
        self.stage = QLabel()
        self.stage.setWordWrap(True)
        h.addWidget(self.stage, 1)
        b = QPushButton('취소')
        b.clicked.connect(lambda: self.job and self.job.cancel())
        h.addWidget(b)
        pv.addLayout(h)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(6)
        pv.addWidget(self.bar)
        tip = QLabel('그동안 지도를 움직이고 다른 작업을 해도 됩니다')
        tip.setObjectName('hint')
        pv.addWidget(tip)
        self.prog.hide()
        v.addWidget(self.prog)
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(lambda: self.job and (self.stage.setText(self.job.stage), self.bar.setValue(int(self.job.progress()))))
        self.card = QLabel()
        self.card.setObjectName('card')
        self.card.setWordWrap(True)
        self.card.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.card)
        h = QHBoxLayout()
        self.btns = []
        for n, tip in (('위치도 이미지 저장', '사업지 범위를 그려 넣고 축척 막대 · 방위표를 붙여 PNG로 저장 (보고서 · 사업계획서용)'),
                       ('엑셀 저장', '건물 · 필지 목록 + 용도지역별 요약 시트')):
            b = QPushButton(n)
            b.setToolTip(tip)
            b.clicked.connect(lambda _, n=n: self.act(n))
            h.addWidget(b)
            self.btns.append(b)
        v.addLayout(h)
        note = QLabel('결과는 끝나면 바로 지도에 추가돼요. 필지엔 토지 정보, 건물엔 건축물대장 + 그 필지 토지 정보가 붙어요 ([설정]에서 끔)')
        note.setObjectName('hint')
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch(1)
        self.show_res()
        self.sync()

    @staticmethod
    def lbl(t):
        x = QLabel(t)
        x.setObjectName('lbl')
        return x

    def sync(self):
        m = self.mode.checkedId()
        self.radius.setVisible(m == 0)
        self.rlab.setVisible(m == 0)
        self.hint.setText(HINTS[m] + ('' if m == 0 or self.logged_in() else ' · 로그인(무료 회원) 필요'))
        self.go.setText(MODES[m][1])

    def msg(self, t, level=Qgis.Warning):
        self.iface.messageBar().pushMessage('좌표랩', t, level, 6)

    def start(self):
        if self.job:
            return self.msg('분석 중 · 끝나거나 [취소]한 뒤에 다시', Qgis.Info)
        m = self.mode.checkedId()
        if m and not self.logged_in():
            return self.msg('사각형 · 다각형 · 선택 객체는 로그인(무료 회원) 필요 · [설정]에 API 키 입력 · 반경은 누구나')
        canvas = self.iface.mapCanvas()
        if m == 3:
            lyr = self.iface.activeLayer()
            if not isinstance(lyr, QgsVectorLayer) or lyr.geometryType() != QgsWkbTypes.PolygonGeometry or not lyr.selectedFeatureCount():
                return self.msg('폴리곤 레이어에서 객체를 먼저 고르세요 (레이어 패널에서 그 레이어 선택)')
            g = QgsGeometry.unaryUnion([f.geometry() for f in lyr.selectedFeatures()])
            return self.run(g, lyr.crs())
        self.tool = Draw(canvas, m, lambda g: self.run(g, canvas.mapSettings().destinationCrs()),
                         lambda t: self.iface.statusBarIface().showMessage(f'좌표랩 · {t}' if t else ''), lambda: release(self.iface, self.tool))
        canvas.setMapTool(self.tool)
        self.msg(HINTS[m], Qgis.Info)

    def run(self, g, crs):
        g = QgsGeometry(g)
        g.transform(QgsCoordinateTransform(crs, UTMK, QgsProject.instance()))
        if g.type() == QgsWkbTypes.PointGeometry:   # 반경 → 64각형
            c, r = g.asPoint(), self.radius.value()
            g = QgsGeometry.fromPolygonXY([[QgsPointXY(c.x() + r * math.cos(a * math.pi / 32), c.y() + r * math.sin(a * math.pi / 32)) for a in range(64)]])
        elif not g.isGeosValid():
            g = g.makeValid()
        kinds = TARGETS[max(self.target.checkedId(), 0)][1]
        try:
            rs = rings(g)
        except ValueError as e:
            return self.msg(f'사업지 분석 · {e}')
        self.n += 1
        name = f'좌표랩_사업지 {self.n}'
        rng = outline(g, f'{name} · 범위', self.mode.checkedId() == 0)
        prj = QgsProject.instance()
        prj.addMapLayer(rng, False)
        prj.layerTreeRoot().insertGroup(0, name).addLayer(rng)   # 분석 중에도 찍은 자리가 보이게
        self.job = Job(kinds, rs, api.setting('bizland', 'true') != 'false', lambda job, ok: self.got(job, ok, g, name, rng.id()))
        self.stage.setText(self.job.stage)
        self.bar.setValue(0)
        self.prog.show()
        self.go.setEnabled(False)
        self.timer.start()
        QgsApplication.taskManager().addTask(self.job)

    def got(self, job, ok, g, name, rid):
        """분석 끝 (QGIS 화면 쪽에서) → 레이어를 「좌표랩_사업지 N」 그룹에 바로 추가 · 그 범위로 확대 · 결과 카드"""
        self.job = None
        self.timer.stop()
        self.prog.hide()
        self.go.setEnabled(True)
        self.after()
        prj = QgsProject.instance()
        root = prj.layerTreeRoot()
        grp = root.findGroup(name)
        if not ok or job.got is None:
            if grp:   # 실패 · 취소면 범위 표시도 지움
                root.removeChildNode(grp)
            return self.msg(f'사업지 분석 · {job.err or "취소"}')
        kinds, got, lands = job.kinds, job.got, job.lands
        grp = grp or root.insertGroup(0, name)
        rng = prj.mapLayer(rid)
        if rng is None:   # 분석 중에 범위 레이어를 지웠으면 다시
            rng = outline(g, f'{name} · 범위', False)
            prj.addMapLayer(rng, False)
            grp.insertLayer(0, rng)
        lyrs = [layer(k, got[k], lands, f"{name} · {'건물' if k == 'buildings' else '필지'}") for k in kinds]
        for lyr in lyrs:
            prj.addMapLayer(lyr, False)
            grp.addLayer(lyr)
        canvas = self.iface.mapCanvas()
        canvas.setExtent(QgsCoordinateTransform(UTMK, canvas.mapSettings().destinationCrs(), prj).transformBoundingBox(g.boundingBox().buffered(30)))
        canvas.refresh()
        self.res = dict(name=name, g=g, layers=lyrs, rid=rng.id(), lands=lands, got=got)
        self.show_res(job.cut, job.note)
        n = ' · '.join(f"{'건물' if k == 'buildings' else '필지'} {len(got[k]):,}" for k in kinds)
        self.msg(f'사업지 분석 끝 · {n} · 지도에 추가됨' + (f' · {job.note}' if job.note else ''), Qgis.Warning if job.note else Qgis.Success)

    def show_res(self, cut=False, note=''):
        r = self.res
        for b in self.btns:
            b.setEnabled(bool(r))
        if not r:
            return self.card.setText('<span style="color:#6b7380">범위 · 대상을 고르고 위 파란 버튼을 누르세요</span>')
        a = r['g'].area()
        b, p = r['got'].get('buildings'), r['got'].get('parcels')
        sub = []
        if b is not None:
            sub.append(f"건물 {len(b):,}동 · 연면적 {sum(float(x.get('gfa') or 0) for x in b):,.0f}㎡")
        if p is not None:
            sub.append(f'필지 {len(p):,}필지')
        uses = {}
        for x in r['lands'].values():
            uses[x.get('use') or '(없음)'] = uses.get(x.get('use') or '(없음)', 0) + 1
        prices = [x['price'] for x in r['lands'].values() if x.get('price')]
        chips = ''.join(f"<span style='background-color:#f3edff;color:#6d28d9'>&nbsp;{k} {n}&nbsp;</span> " for k, n in sorted(uses.items(), key=lambda kv: -kv[1])[:3])
        if prices:
            chips += f"<span style='background-color:#eef4ff;color:#1d5fbf'>&nbsp;평균 {sum(prices) / len(prices):,.0f}원/㎡&nbsp;</span>"
        self.card.setText(f"<b style='font-size:13px'>{r['name'].split('_')[-1]} · {a:,.0f}㎡ ({a / PY:,.0f}평)</b><br>"
                          f"<span style='color:#6b7380'>{' · '.join(sub)}{' · 상한 초과로 일부만' if cut else ''}</span><br>{chips}"
                          + f"<br><span style='color:#15803d;font-weight:600'>지도에 추가됨</span><span style='color:#6b7380'> · 레이어 패널 「{r['name']}」</span>"
                          + (f"<br><span style='color:#b45309'>{note}</span>" if note else ''))

    def act(self, name):
        r = self.res
        if not r:
            return
        if not self.logged_in():
            return self.msg(f'{name} · 로그인(무료 회원) 필요 · [설정]에 API 키 입력')
        if name == '위치도 이미지 저장':
            rng = QgsProject.instance().mapLayer(r['rid'])
            if rng is None:   # 범위 레이어를 지웠으면 다시 만들어 넣음
                rng = QgsProject.instance().addMapLayer(outline(r['g'], f"{r['name']} · 범위"))
                r['rid'] = rng.id()
            import processing
            return processing.execAlgorithmDialog('coordlab:capture', {'INPUT': rng.id()})
        path, _ = QFileDialog.getSaveFileName(self, '엑셀 저장', os.path.join(api.folder(), f"{r['name']}_{datetime.now():%Y%m%d}.xlsx"), 'Excel (*.xlsx)')
        if not path:
            return
        try:
            save_xlsx(path, r['layers'], r['lands'])
        except (OSError, RuntimeError) as e:   # 열려 있는 파일 · 지운 레이어
            return QMessageBox.warning(self, '좌표랩', f'저장 실패 · {e}\n(엑셀에서 열려 있으면 닫고 다시)')
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
