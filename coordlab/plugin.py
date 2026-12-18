"""좌표랩 QGIS 플러그인: 프로세싱 도구 · 검색창(zl) · 좌표랩 패널 (왼쪽 아이콘 줄: 식별 · 레이어 · 분석 · 지오코딩 · 캡처 · 설정) · 화면 캡처 · 엑셀 끌어 놓기"""
import html
import os
import re
from datetime import datetime

from qgis.core import (NULL, Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsField, QgsGeometry,
                       QgsLocatorFilter, QgsLocatorResult, QgsMapRendererParallelJob, QgsMapSettings, QgsMarkerSymbol, QgsPalLayerSettings, QgsPointXY, QgsProject,
                       QgsRasterLayer, QgsRectangle, QgsSingleSymbolRenderer, QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling, QgsWkbTypes)
from qgis.gui import QgsCustomDropHandler, QgsMapToolEmitPoint, QgsRubberBand
from qgis.PyQt.QtCore import QEventLoop, QPoint, QSize, Qt, QTimer, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPen, QPixmap
from qgis.PyQt.QtWidgets import (QAbstractItemView, QAction, QActionGroup, QApplication, QButtonGroup, QCheckBox, QDockWidget, QFormLayout, QHBoxLayout,
                                 QFrame, QHeaderView, QLabel, QLineEdit, QFileDialog, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
                                 QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from . import api, biz, bounds, geo, vworld, xlsx
from .algs import Capture, Provider
from .biz import release

ICON = os.path.join(os.path.dirname(__file__), 'icon.png')
PIN = os.path.join(os.path.dirname(__file__), 'pick.svg')
VW = 'https://xdworld.vworld.kr/2d/{}/service/{{z}}/{{x}}/{{y}}.{}'
BASEMAPS = [('브이월드 기본', [('Base', 'png', 19)]), ('브이월드 위성', [('Satellite', 'jpeg', 19)]),
            ('브이월드 위성 + 이름', [('Satellite', 'jpeg', 19), ('Hybrid', 'png', 19)]), ('브이월드 회색', [('white', 'png', 18)]),
            ('브이월드 야간', [('midnight', 'png', 18)]), ('OpenStreetMap', [('https://tile.openstreetmap.org/{z}/{x}/{y}.png', '', 19)])]
SWATCH = ['#f2efe6', '#4c5a3c', '#4c5a3c', '#d9d9d9', '#1c2533', '#eae6dc']   # 배경지도 메뉴 색 견본
BASE = 'coordlab_base'
SEUM = 'https://www.eais.go.kr/moct/bci/aza01/BCIAZA01F02?returnUrl=%2Fbci%2FBCIAAA02L01'   # 세움터 건축물대장 발급 (회원 로그인 · 비회원 발급 · 주소로 바로 여는 주소는 없음)


def in_korea(lat, lon):
    return 33 <= lat <= 39 and 124 <= lon <= 132


def basemap(iface, i):
    """배경지도 (키 없는 타일): 누를 때마다 레이어 하나 추가 (맨 아래) · 끄기 · 지우기는 레이어 패널에서"""
    prj, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
    empty = not prj.mapLayers()
    name, tiles = BASEMAPS[i]
    for j, (k, ext, zmax) in enumerate(tiles):
        url = k if k.startswith('http') else VW.format(k, ext)
        lyr = QgsRasterLayer(f'type=xyz&url={url}&zmin=0&zmax={zmax}', name if j == 0 else name.replace('위성 + 이름', '이름'), 'wms')
        if not lyr.isValid():
            return iface.messageBar().pushMessage('좌표랩', f'배경지도 열기 실패 · {name}', Qgis.Warning, 5)
        lyr.setCustomProperty(BASE, 1)
        prj.addMapLayer(lyr, False)
        root.insertLayer(len(root.children()) - j, lyr)   # 맨 아래 (이름 층은 위성 위)
    if empty:   # 빈 프로젝트면 한국으로
        tr = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), prj.crs(), prj)
        iface.mapCanvas().setExtent(tr.transformBoundingBox(QgsRectangle(124.5, 33, 131.5, 38.8)))
        iface.mapCanvas().refresh()


def boundary(iface, level):
    """배경지도 메뉴 › 경계 (누구나): 지금 화면에 걸친 경계만 「좌표랩_경계 · 읍면동」 레이어로 추가 (배경지도 바로 위)"""
    prj, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
    canvas = iface.mapCanvas()
    rect = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem('EPSG:4326'), prj).transformBoundingBox(canvas.extent())
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        items = bounds.load(level, rect if prj.mapLayers() else None)
    except api.ApiError as e:
        return iface.messageBar().pushMessage('좌표랩', str(e), Qgis.Warning, 6)
    finally:
        QApplication.restoreOverrideCursor()
    lyr = bounds.layer(level, items)
    prj.addMapLayer(lyr, False)
    kids = root.children()
    pos = next((i for i, n in enumerate(kids) if getattr(n, 'layer', lambda: None)() and n.layer().customProperty(BASE)), len(kids))
    root.insertLayer(pos, lyr)   # 배경지도 바로 위
    iface.messageBar().pushMessage('좌표랩', f'{lyr.name()} {len(items):,}개 (지금 화면 범위)', Qgis.Info, 3)


def snap(iface):
    """[캡처] 지금 화면 그대로 → 고해상도 PNG · 클립보드 · [설정] 저장 폴더 (로그인 · 사용량 없음)"""
    canvas = iface.mapCanvas()
    ms = QgsMapSettings(canvas.mapSettings())
    k = int(api.setting('snapx', 2))
    ms.setOutputSize(ms.outputSize() * k)
    ms.setOutputDpi(ms.outputDpi() * k)
    job = QgsMapRendererParallelJob(ms)
    loop = QEventLoop()
    job.finished.connect(loop.quit)
    job.start()
    if job.isActive():
        loop.exec_()
    img = job.renderedImage().convertToFormat(QImage.Format_RGB32)
    if api.setting('snapmarks', 'true') != 'false':
        p = QPainter(img)
        Capture.marks(p, img.size(), ms.outputDpi(), round(canvas.scale()), {'TITLE': False, 'NORTH': True, 'SCALEBAR': True, 'FOOTER': True}, '', ms.destinationCrs())
        p.end()
    done, path = [], ''
    if api.setting('snapclip', 'true') != 'false':
        QApplication.clipboard().setImage(img)
        done.append('클립보드에 복사됨 (Ctrl+V)')
    if api.setting('snapfile', 'true') != 'false':
        os.makedirs(api.folder(), exist_ok=True)
        path = os.path.join(api.folder(), f'화면_{datetime.now():%Y%m%d_%H%M%S}.png')
        done.append('파일 저장' if img.save(path, 'PNG', 75) else '파일 저장 실패')
    m = iface.messageBar().createMessage('좌표랩', '화면 캡처 · ' + (' · '.join(done) or '옵션이 모두 꺼짐 (캡처 아이콘 오른쪽 클릭)'))
    if path:
        b = QPushButton('파일 열기')
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
        m.layout().addWidget(b)
    iface.messageBar().pushWidget(m, Qgis.Success, 6)


def snap_menu(parent):
    """캡처 아이콘 오른쪽 클릭: 옵션 (바꾸는 즉시 저장)"""
    m = QMenu(parent)
    for k, t in (('snapmarks', '축척 막대 · 방위표 · 날짜 넣기'), ('snapclip', '클립보드에 복사'), ('snapfile', '파일로도 저장 ([설정] 「저장 폴더」)')):
        a = m.addAction(t)
        a.setCheckable(True)
        a.setChecked(api.setting(k, 'true') != 'false')
        a.toggled.connect(lambda on, k=k: api.set_setting(k, 'true' if on else 'false'))
    m.addSection('해상도')
    g = QActionGroup(m)
    for x in (1, 2, 3):
        a = m.addAction(f'화면 × {x}')
        a.setCheckable(True)
        a.setChecked(int(api.setting('snapx', 2)) == x)
        g.addAction(a)
        a.triggered.connect(lambda _, x=x: api.set_setting('snapx', x))
    return m


class Drop(QgsCustomDropHandler):
    """지도 · 레이어 패널에 .xlsx · .xls · .csv 를 끌어 놓으면 → 패널 [지오코딩] 화면에서 열기"""

    def __init__(self, take):
        super().__init__()
        self.take = take

    def customUriProviderKey(self):
        return 'coordlab'

    def handleFileDrop(self, path):
        if os.path.splitext(path)[1].lower() not in geo.EXT:
            return False
        QTimer.singleShot(0, lambda: self.take(path))
        return True


_band = []   # 지번 검색으로 강조한 필지 테두리 (다음 검색 때 바꿈)


def clear_band(canvas):
    while _band:
        canvas.scene().removeItem(_band.pop())


def highlight(iface, x, y):
    """검색으로 간 자리(EPSG:5179)의 필지 → 보라 테두리 3번 깜빡인 뒤 얇게 남김"""
    def done(r, err):
        if err or not r.get('geom'):
            return
        canvas = iface.mapCanvas()
        crs = canvas.mapSettings().destinationCrs()
        g = QgsGeometry.fromPolygonXY([[QgsPointXY(c[i], c[i + 1]) for i in range(0, len(c) - 1, 2)] for c in r['geom']])
        g.transform(QgsCoordinateTransform(UTMK, crs, QgsProject.instance()))
        clear_band(canvas)
        b = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
        b.setColor(QColor(109, 40, 217, 25))
        b.setStrokeColor(QColor('#6d28d9'))
        b.setWidth(2)
        b.setToGeometry(g)
        _band.append(b)
        canvas.flashGeometries([g], crs, QColor(109, 40, 217, 220), QColor(109, 40, 217, 0), 3, 500)
        iface.messageBar().pushMessage('좌표랩', ' · '.join(filter(None, [short(r.get('jibun')), r.get('use'), f"{r['site']:,.0f}㎡" if r.get('site') else ''])), Qgis.Info, 5)
    api.call_async(f'/api/parcel?x={x:.1f}&y={y:.1f}', None, done)


VERSION = next((l.split('=', 1)[1].strip() for l in open(os.path.join(os.path.dirname(__file__), 'metadata.txt'), encoding='utf-8') if l.startswith('version=')), '')


class Search(QgsLocatorFilter):
    """검색창(Ctrl+K)에 'zl 판교역로 166' → 좌표랩 주소 · 건물명 · 장소 → 고르면 그 자리로 이동"""

    def __init__(self, iface):
        super().__init__()
        self.iface = iface

    def clone(self):
        return Search(self.iface)

    def name(self):
        return 'coordlab'

    def displayName(self):
        return '좌표랩 주소'

    def prefix(self):
        return 'zl'

    def fetchResults(self, text, context, feedback):
        if len(text.strip()) < 2 or feedback.isCanceled():
            return
        try:
            rows = api.call('/api/search?q=' + QUrl.toPercentEncoding(text.strip()[:100]).data().decode())['results']
        except api.ApiError:
            return
        for r in rows[:20]:
            if r.get('lon') is None:
                continue
            res = QgsLocatorResult()
            res.filter = self
            res.displayString = r.get('road_addr') or r.get('jibun_addr') or r.get('bld_nm') or ''
            res.description = ' · '.join(filter(None, [r.get('bld_nm'), r.get('jibun_addr') if r.get('road_addr') else '']))
            res.group = {'장소': '장소', '건물명': '건물명'}.get(r.get('group'), '주소')
            d = [r['lon'], r['lat'], r.get('cx') or r.get('x'), r.get('cy') or r.get('y')]   # cx · cy: 건물 가운데 (EPSG:5179)
            res.setUserData(d) if hasattr(res, 'setUserData') else setattr(res, 'userData', d)   # 3.18 부터 setUserData
            self.resultFetched.emit(res)

    def triggerResult(self, result):
        d = result.userData() if callable(result.userData) else result.userData
        lon, lat, cx, cy = (list(d) + [None, None])[:4]
        zoom_to(self.iface, lon, lat)
        highlight(self.iface, *((cx, cy) if cx is not None else utmk(lon, lat)))   # 지번 · 주소 자리 필지 강조


def utmk(lon, lat):
    u = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), UTMK, QgsProject.instance()).transform(QgsPointXY(lon, lat))
    return u.x(), u.y()


def zoom_to(iface, lon, lat):
    """그 자리로 확대 (반경 약 130m · 어느 좌표계든) + 깜빡임"""
    canvas = iface.mapCanvas()
    tr = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), canvas.mapSettings().destinationCrs(), QgsProject.instance())
    p = tr.transform(QgsPointXY(lon, lat))
    q = tr.transform(QgsPointXY(lon + .0015, lat + .0012))
    d = max(abs(q.x() - p.x()), abs(q.y() - p.y()))
    canvas.setExtent(QgsRectangle(p.x() - d, p.y() - d, p.x() + d, p.y() + d))
    canvas.refresh()
    canvas.flashGeometries([QgsGeometry.fromPointXY(p)], canvas.mapSettings().destinationCrs(), QColor(229, 72, 77, 230), QColor(229, 72, 77, 0), 2, 400)


def bld_text(b):
    """/api/parcel bld → '근린생활시설 · 철근콘크리트 · 지상 4층 · 연면적 1,186㎡ · 사용승인 1998-06-12'"""
    if not b:
        return ''
    fl = ' · '.join(x for x in (f"지상 {b['gro']}층" if b.get('gro') else '', f"지하 {b['und']}층" if b.get('und') else '') if x)
    ap = str(b.get('appr') or '')
    return ' · '.join(x for x in (b.get('use'), b.get('struct'), fl, f"연면적 {b['gfa']:,.0f}㎡" if b.get('gfa') else '',
                                  f'사용승인 {ap[:4]}-{ap[4:6]}-{ap[6:8]}' if len(ap) == 8 else ap) if x)


def dock_icon(floating):
    """패널 [빼기] (떠 있지 않을 때) · [넣기] (떠 있을 때) 아이콘"""
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor('#3b4350'), 2.4))
    if floating:
        p.drawRoundedRect(4, 6, 24, 20, 2, 2)
        p.fillRect(19, 7, 8, 18, QColor(59, 67, 80, 110))
    else:
        p.drawRoundedRect(4, 10, 17, 16, 2, 2)
        p.drawLine(15, 17, 28, 4)
        p.drawLine(20, 4, 28, 4)
        p.drawLine(28, 4, 28, 12)
    p.end()
    return QIcon(pm)


def scroll(w):
    sa = QScrollArea()
    sa.setWidget(w)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sa.viewport().setAutoFillBackground(False)
    w.setAutoFillBackground(False)
    return sa


RAIL = {   # 왼쪽 아이콘 줄 그림 (24 칸 선 그림)
    '식별': '<circle cx="12" cy="12" r="8"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
    '레이어': '<path d="M12 3 3 8l9 5 9-5-9-5Z"/><path d="m3 13 9 5 9-5"/>',
    '분석': '<circle cx="12" cy="12" r="8" stroke-dasharray="3 3"/><rect x="9" y="9" width="6" height="6"/>',
    '지오코딩': '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    '캡처': '<rect x="3" y="6" width="18" height="14" rx="2"/><path d="M8 6l1.5-2.5h5L16 6"/><circle cx="12" cy="13" r="3.5"/>',
    '설정': '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/>'}
PAGES = {0: '식별', 1: '지오코딩', 2: '분석', 3: '레이어', 4: '설정'}   # 쌓기 순서 → 제목


def rail_icon(name, off='#4a5260'):
    """아이콘 줄 그림: 꺼짐 회색(off) · 켜짐 파랑"""
    ic = QIcon()
    for color, state in ((off, QIcon.Off), ('#1d5fbf', QIcon.On)):
        pm = QPixmap()
        pm.loadFromData(('<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 24 24" fill="none" '
                         f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{RAIL[name]}</svg>').encode(), 'SVG')
        ic.addPixmap(pm, QIcon.Normal, state)
    return ic


def swatch(c):
    pm = QPixmap(22, 14)
    pm.fill(QColor(c))
    return QIcon(pm)


FIELDS = [('번호', QVariant.Int), ('도로명주소', QVariant.String), ('지번', QVariant.String), ('건물명', QVariant.String), ('우편번호', QVariant.String),
          ('찾은방식', QVariant.String), ('거리_m', QVariant.Double), ('경도', QVariant.Double), ('위도', QVariant.Double), ('식별일시', QVariant.String),
          ('용도지역', QVariant.String), ('지목', QVariant.String), ('면적_㎡', QVariant.Double), ('공시지가', QVariant.Double), ('기준년도', QVariant.String),
          ('지역지구', QVariant.String), ('PNU', QVariant.String), ('건축물대장', QVariant.String)]   # 용도지역 ~ PNU: 토지 정보 ([토지 정보] 켜면) · 건축물대장: 그 자리 건물 요약
UTMK = QgsCoordinateReferenceSystem('EPSG:5179')
EUM = 'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu={}&mode=search&isNoScr=script&selGbn=umd'
TAG = 'coordlab_pick'   # 이 표시가 붙은 레이어 하나에 계속 쌓음
NAME = '좌표랩_식별지점'
WAIT = '조회 중…'
XY = '좌표만'          # 주소 검색을 끄고 찍은 점 (사용량 없음)
NOADDR = (WAIT, XY, '오류', '실패')
COLS = ['#', '주소', '건물명', '정확도', '용도지역', '공시지가', '']
RV = len(COLS) - 1   # 돋보기 칸 (누르면 확대)
LANDCOLS = (4, 5)


def short(addr):
    """시 · 도 · 시군구를 떼고 짧게: '경기도 성남시 분당구 판교역로 166' → '판교역로 166' (세종처럼 시군구가 없어도 됨)"""
    w = (addr or '').split()[1:]
    while len(w) > 2 and w[0][-1] in '시군구':
        w = w[1:]
    return ' '.join(w) or addr or ''


QSS = '''
QWidget#zl{background:#f6f7f9;color:#1f2733}
QLabel#title{font-weight:700;font-size:13px}
QLabel#chip{background:#e8f0fc;color:#1d5fbf;border-radius:4px;padding:1px 6px;font-size:11px;font-weight:600}
QLabel#plan{color:#4a5260;font-size:11px}
QLabel#lbl{color:#6b7380;font-size:11px;font-weight:600;margin-top:4px}
QLabel#hint{color:#6b7380}
QLabel#sub{color:#6b7380;font-size:11px;margin-left:36px}
QFrame#drop{background:#fbfcfe;border:2px dashed #b9c4d4;border-radius:10px}
QFrame#drop[on="true"]{background:#eef4ff;border-color:#1d5fbf}
QLabel#card{background:#fff;border:1px solid #e1e5ea;border-radius:8px;padding:9px}
QFrame#cardf{background:#fff;border:1px solid #e1e5ea;border-radius:8px}
QFrame#rail{background:#eef0f3;border-right:1px solid #dde1e6}
QFrame#rail QToolButton{border:0;border-radius:8px;padding:6px 0 5px;color:#4a5260;font-size:11px;font-weight:600;background:transparent}
QFrame#rail QToolButton:hover{background:#e3e6eb}
QFrame#rail QToolButton:checked{background:#fff;color:#1d5fbf}
QLabel#head{font-weight:700;font-size:14px}
QToolButton#go{background:#1d5fbf;color:#fff;border:1.5px solid #1d5fbf;border-radius:7px;padding:7px;font-weight:700}
QToolButton#go:hover{background:#174c99;border-color:#174c99}
QToolButton#go:checked{background:#eef4ff;color:#1d5fbf;border-color:#1d5fbf}
QPushButton#rchip{padding:4px 2px}
QSpinBox#num{background:#fff;border:1px solid #c9d0da;border-radius:6px;padding:4px 7px;font-weight:600}
QSpinBox#num:focus{border-color:#1d5fbf}
QFrame#seg{background:#e9ecf0;border-radius:8px}
QFrame#seg QPushButton{background:transparent;border:0;border-radius:6px;padding:6px 2px;color:#4a5260;font-weight:600}
QFrame#seg QPushButton:hover{color:#1d5fbf}
QFrame#seg QPushButton:checked{background:#fff;color:#1d5fbf}
QToolButton#icon{border:0;border-radius:6px;padding:4px;background:transparent}
QToolButton#icon:hover{background:#e6e9ee}
QToolButton::menu-indicator{image:none;width:0}
QToolButton#tool{background:#fff;border:1px solid #d5dae1;border-radius:6px;padding:5px 8px;color:#2b3340;font-weight:600}
QToolButton#tool:checked{background:#eef4ff;border-color:#1d5fbf;color:#1d5fbf}
QPushButton{background:#fff;border:1px solid #d5dae1;border-radius:6px;padding:5px 8px;color:#2b3340}
QPushButton:hover{border-color:#1d5fbf}
QPushButton:pressed,QPushButton:checked{background:#eef4ff;border-color:#1d5fbf;color:#1d5fbf}
QPushButton:disabled{color:#a0a7b1;background:#f1f2f4;border-color:#e4e7eb}
QPushButton#primary,QToolButton#primary{background:#1d5fbf;color:#fff;border:0;border-radius:6px;font-weight:600;padding:8px 14px}
QPushButton#primary:hover,QToolButton#primary:hover{background:#174c99}
QPushButton#primary:disabled{background:#a9bfe0}
QLineEdit{background:#fff;border:1px solid #c9d0da;border-radius:6px;padding:5px 7px}
QLineEdit:focus{border-color:#1d5fbf}
QComboBox{background:#fff;border:1px solid #c9d0da;border-radius:6px;padding:4px 8px;color:#1f2733;min-height:18px}
QComboBox:hover,QComboBox:focus,QComboBox:on{border-color:#1d5fbf}
QComboBox:disabled{color:#a0a7b1;background:#f1f2f4;border-color:#e4e7eb}
QComboBox::drop-down{border:0;width:24px}
QComboBox::down-arrow{image:url({CHEV});width:10px;height:6px}
QComboBox QAbstractItemView{background:#fff;border:1px solid #d5dae1;border-radius:6px;padding:4px;outline:0;selection-background-color:#eef4ff;selection-color:#1d5fbf}
QCheckBox#sw{spacing:8px;font-weight:600}
QCheckBox#sw::indicator{width:28px;height:16px;image:url({OFF})}
QCheckBox#sw::indicator:checked{image:url({ON})}
QTableWidget{background:#fff;border:1px solid #e1e5ea;border-radius:6px;gridline-color:#f0f1f3;selection-background-color:#dbe8fb;selection-color:#1f2733}
QHeaderView::section{background:#f3f4f6;border:0;padding:3px;color:#4a5260}
QScrollArea{background:transparent;border:0}
QProgressBar{background:#e6e9ee;border:0;border-radius:3px}
QProgressBar::chunk{background:#1d5fbf;border-radius:3px}
QMenu{background:#fff;border:1px solid #d5dae1;border-radius:6px;padding:4px}
QMenu::item{padding:5px 22px 5px 8px;border-radius:4px;color:#1f2733}
QMenu::item:selected{background:#eef4ff;color:#1d5fbf}
QMenu::item:disabled{color:#6b7380;font-weight:700}
QMenu::item:disabled:selected{background:transparent}
QMenu::separator{height:1px;background:#eceef2;margin:4px 2px}
QMenu::icon{padding-left:6px}
'''.replace('{ON}', os.path.join(os.path.dirname(__file__), 'sw_on.svg').replace(os.sep, '/')).replace('{CHEV}', os.path.join(os.path.dirname(__file__), 'chev.svg').replace(os.sep, '/')).replace('{OFF}', os.path.join(os.path.dirname(__file__), 'sw_off.svg').replace(os.sep, '/'))


def lbl(t, name='lbl'):
    x = QLabel(t)
    x.setObjectName(name)
    x.setWordWrap(True)
    return x


def val(f, n):
    v = f[n]
    return '' if v is None or v == NULL else v


class Num(QTableWidgetItem):
    """번호 칸은 숫자로 정렬 (글자 정렬이면 10 이 2 보다 앞)"""

    def __lt__(self, other):
        return (self.data(Qt.UserRole + 1) or 0) < (other.data(Qt.UserRole + 1) or 0)


class SettingsBox(QWidget):
    """[설정] 화면: 바꾸는 즉시 저장 (확인 버튼 없음)"""

    def __init__(self):
        super().__init__()
        self.lic = {}   # /api/license 응답 (키가 확인되면 'key' 있음 = 로그인)
        self.on_plan = lambda r: None
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 6, 4, 4)
        v.addWidget(lbl('계정'))
        f = QFormLayout()
        v.addLayout(f)
        self.key = QLineEdit(api.setting('key'))
        self.key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.key.setPlaceholderText('미입력 시 체험판')
        self.key.setToolTip('내 계정 › API 키 붙여 넣기 = 로그인. 비우면 이 PC 체험 10,000건')
        self.key.editingFinished.connect(self.save_key)
        h = QHBoxLayout()
        h.addWidget(self.key, 1)
        b = QPushButton('키 발급')
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(api.SITE + '/login.html?join')))
        h.addWidget(b)
        f.addRow('API 키', h)
        self.used = QLabel('—')
        self.used.setWordWrap(True)
        f.addRow('요금제', self.used)
        v.addWidget(lbl('사업지 내보내기'))
        for k, t, d in (('bizland', '필지 · 건물에 토지 정보', '용도지역 · 지목 · 면적 · 공시지가 · 5년 추이 · 이용 · 도로 · 지형 · 소유 구분 (건물엔 그 필지 것)'),
                        ('bizbld', '건물에 건축물대장', '용도 · 구조 · 연면적 · 건폐율 · 용적률 · 층수 · 높이 · 세대 · 주차 · 사용승인일')):
            c = self.switch(t, k, 'true')
            c.setToolTip(d)
            v.addWidget(c)
        v.addWidget(lbl('저장 폴더 · 캡처 · 위치도 이미지 · 엑셀'))
        h = QHBoxLayout()
        self.folder = QLabel()
        self.folder.setWordWrap(True)
        self.folder.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # 긴 경로가 패널을 넓혀 처음 열 때 오른쪽이 잘리지 않게
        self.folder.setToolTip('비워 두면 다운로드 폴더 안 「coordlab capture」')
        h.addWidget(self.folder, 1)
        b = QPushButton('변경')
        b.clicked.connect(self.pick_folder)
        h.addWidget(b)
        b = QPushButton('기본')
        b.setToolTip('다운로드 › coordlab capture 로 되돌리기')
        b.clicked.connect(lambda: (api.set_setting('folder', ''), self.show_folder()))
        h.addWidget(b)
        b = QPushButton('열기')
        b.clicked.connect(lambda: (os.makedirs(api.folder(), exist_ok=True), QDesktopServices.openUrl(QUrl.fromLocalFile(api.folder()))))
        h.addWidget(b)
        v.addLayout(h)
        self.show_folder()
        v.addStretch(1)
        links = QLabel(f'<a href="{api.SITE}/">내 계정</a> · <a href="{api.SITE}/help.html#qgis">도움말</a> · <a href="mailto:reducelab@naver.com">문의</a>'
                       f'<span style="color:#888"> · v{VERSION}</span>')
        links.setOpenExternalLinks(True)
        v.addWidget(links)
        self.later = QTimer(self)   # 연달아 찍을 때는 마지막에 한 번만 사용량을 다시 물음
        self.later.setSingleShot(True)
        self.later.setInterval(1500)
        self.later.timeout.connect(self.check)
        self.check()

    @staticmethod
    def switch(text, key, default):
        """켜고 끄는 스위치 (바꾸는 즉시 저장)"""
        c = QCheckBox(text)
        c.setObjectName('sw')
        c.setChecked(api.setting(key, default) == 'true')
        c.toggled.connect(lambda on: api.set_setting(key, 'true' if on else 'false'))
        return c

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, '좌표랩 · 저장 폴더', api.folder())
        if d:
            api.set_setting('folder', d)
            self.show_folder()

    def show_folder(self):
        d = api.setting('folder')
        t = d or '다운로드 › coordlab capture <span style="color:#6b7380">(기본)</span>'
        self.folder.setText(self.fontMetrics().elidedText(d, Qt.ElideMiddle, 210) if d else t)
        self.folder.setToolTip(d or api.DL)

    def logged_in(self):
        return bool(self.lic.get('key'))

    def save_key(self):
        if self.key.text().strip() != api.setting('key'):
            api.set_setting('key', self.key.text().strip())
            self.check()

    def check(self):
        self.used.setText('조회 중…')
        api.call_async('/api/license', None, self.show_usage)

    def show_usage(self, r, err):
        self.lic = {} if err else r
        self.on_plan(self.lic)
        if err:
            return self.used.setText(f'연결 실패 · {err}')
        ana = f" · 사업지 분석 {r.get('ana', 0)} / {r['ana_limit']}회" if r.get('ana_limit') else ''
        self.used.setText(api.plan_text(r) + ana)


class Panel(QDockWidget):
    """「좌표랩」 패널: 왼쪽 아이콘 줄 + 화면 (식별 · 레이어 · 분석 · 지오코딩 · 설정) (식별 결과 = 「좌표랩_식별지점」 점 레이어)"""

    def __init__(self, iface, pick):
        super().__init__('좌표랩', iface.mainWindow())
        self.setObjectName('CoordLabPanel')
        self.iface = iface
        w = QWidget()
        w.setObjectName('zl')
        w.setStyleSheet(QSS)
        root = QHBoxLayout(w)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        rail = QFrame()   # 왼쪽 아이콘 줄: 식별 · 레이어 · 분석 · 지오코딩 … 캡처 · 설정
        rail.setObjectName('rail')
        rail.setFixedWidth(60)
        rv = QVBoxLayout(rail)
        rv.setContentsMargins(5, 8, 5, 8)
        rv.setSpacing(4)
        self.tabgrp = QButtonGroup(self)

        def rbtn(name, tip):
            b = QToolButton()
            b.setText(name)
            b.setIcon(rail_icon(name))
            b.setIconSize(QSize(20, 20))
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.setToolTip(tip)
            rv.addWidget(b)
            return b
        for i, tip in ((0, '주소 · 좌표 검색 · 지도에서 식별 · 식별 결과'), (3, '배경지도 · 행정경계 · VWorld 주제도'),
                       (2, '사업지 분석: 반경 · 사각형 · 다각형 안 건물 · 필지'), (1, '엑셀 · CSV 주소를 좌표로 한꺼번에')):
            b = rbtn(PAGES[i], tip)
            b.setCheckable(True)
            self.tabgrp.addButton(b, i)
        rv.addStretch(1)
        cam = rbtn('캡처', '지금 화면 캡처 → 클립보드 · 저장 폴더 (오른쪽 클릭: 옵션)')
        cam.clicked.connect(lambda: snap(iface))
        cam.setContextMenuPolicy(Qt.CustomContextMenu)
        cam.customContextMenuRequested.connect(lambda pos: snap_menu(cam).exec_(cam.mapToGlobal(pos)))
        b = rbtn('설정', 'API 키 · 저장 폴더 · 내보내기')
        b.setCheckable(True)
        self.tabgrp.addButton(b, 4)
        self.tabgrp.button(0).setChecked(True)
        self.tabgrp.buttonClicked.connect(lambda *_: self.goto(self.tabgrp.checkedId()))
        root.addWidget(rail)
        body = QWidget()
        root.addWidget(body, 1)
        v = QVBoxLayout(body)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)
        h = QHBoxLayout()   # 위 줄: 지금 화면 이름 · 요금제 · 잔여 · [빼기]
        self.head = lbl('식별', 'head')
        self.head.setWordWrap(False)
        h.addWidget(self.head)
        self.chip = lbl('체험판', 'chip')
        self.chip.setWordWrap(False)
        h.addWidget(self.chip)
        h.addStretch(1)
        self.plan = QLabel()
        self.plan.setObjectName('plan')
        h.addWidget(self.plan)
        self.dockb = QToolButton()
        self.dockb.setObjectName('icon')
        self.dockb.clicked.connect(self.toggle_float)
        h.addWidget(self.dockb)
        v.addLayout(h)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        self.settings = SettingsBox()
        self.n = 0   # 식별한 점 수 (위 줄 제목에)
        self.tool = None   # 지도에서 식별 도구 (CoordLab 이 넣어 줌)

        page = QWidget()
        pv = QVBoxLayout(page)
        pv.setContentsMargins(0, 8, 0, 0)
        h = QHBoxLayout()
        self.q = QLineEdit()
        self.q.setPlaceholderText('주소 · 지번 · 건물명 · 좌표 (36.41, 128.16)')
        self.q.setClearButtonEnabled(True)
        self.q.returnPressed.connect(self.find)
        h.addWidget(self.q, 1)
        b = QPushButton('검색')   # 파란 버튼은 [지도에서 식별 시작] 하나만
        b.clicked.connect(self.find)
        h.addWidget(b)
        pv.addLayout(h)
        self.go = QToolButton()   # 꺼짐: 파란 [지도에서 식별 시작] · 켜짐: 옅은 파랑 「지도를 누르세요 · 끄기 Esc」 (메뉴의 [지도에서 식별]과 같이 켜지고 꺼짐)
        self.go.setObjectName('go')
        self.go.setCheckable(True)
        self.go.setIcon(rail_icon('식별', '#ffffff'))
        self.go.setIconSize(QSize(16, 16))
        self.go.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.go.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.go.clicked.connect(lambda: pick.trigger())
        pick.toggled.connect(self.go_ui)
        self.go_ui(pick.isChecked())
        pv.addWidget(self.go)
        h = QHBoxLayout()
        self.lookup = QCheckBox('주소')
        self.lookup.setToolTip('끄면 지도에서 식별할 때 점 · 좌표 · 로드뷰만 (사용량 0, 키 불필요)')
        self.lookup.setChecked(api.setting('lookup', 'true') != 'false')
        self.lookup.toggled.connect(lambda on: api.set_setting('lookup', 'true' if on else 'false'))
        h.addWidget(self.lookup)
        self.land = QCheckBox('토지 정보')
        self.land.setToolTip('용도지역 · 공시지가 · 지목 · 면적도 (그 자리 필지 · 로그인 없이 하루 300필지)')
        self.land.setChecked(api.setting('land', 'false') == 'true')
        self.land.toggled.connect(lambda on: (api.set_setting('land', 'true' if on else 'false'), self.land_cols()))
        h.addWidget(self.land)
        h.addStretch(1)
        pv.addLayout(h)

        self.card = QLabel()
        self.card.setWordWrap(True)
        self.card.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card.setObjectName('card')
        pv.addWidget(self.card)
        self.btns = []
        for row in (('확대', '도로명 복사', '지번 복사', '좌표 복사'), ('로드뷰', '토지이음', '세움터', '삭제')):
            h = QHBoxLayout()
            for name in row:
                b = QPushButton(name)
                b.clicked.connect(lambda _, n=name: self.act(n))
                h.addWidget(b)
                self.btns.append(b)
            pv.addLayout(h)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(20)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        hd = self.table.horizontalHeader()
        hd.setSectionResizeMode(QHeaderView.Interactive)
        hd.setSectionResizeMode(1, QHeaderView.Stretch)
        for c, wd in ((0, 36), (2, 110), (3, 44), (4, 96), (5, 74), (RV, 26)):
            self.table.setColumnWidth(c, wd)
        self.table.horizontalHeaderItem(RV).setToolTip('누르면 그 자리로 확대')
        self.table.sortItems(int(api.setting('sortcol', 0)), Qt.SortOrder(int(api.setting('sortord', 0))))
        self.table.setSortingEnabled(True)   # 머리글 클릭 = 정렬 ▲▼
        hd.sortIndicatorChanged.connect(lambda c, o: (api.set_setting('sortcol', c), api.set_setting('sortord', int(o))))
        self.table.currentCellChanged.connect(lambda *_: self.show_cur())
        self.table.cellClicked.connect(lambda r, c: c == RV and self.act('확대'))
        self.table.cellDoubleClicked.connect(lambda *_: self.act('확대'))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.row_menu)
        pv.addWidget(self.table, 1)
        h = QHBoxLayout()
        for name in ('전체 복사', '엑셀 저장', '전체 삭제'):
            b = QPushButton(name)
            b.clicked.connect(lambda _, n=name: self.act(n))
            h.addWidget(b)
        pv.addLayout(h)
        self.stack.addWidget(page)
        self.geo = geo.GeoTab(iface)
        self.geo.after = self.settings.check
        self.stack.addWidget(scroll(self.geo))
        self.biz = biz.BizTab(iface, self.settings.logged_in)
        self.biz.after = self.settings.check
        self.stack.addWidget(scroll(self.biz))   # 패널이 낮아도 눌리지 않게 스크롤
        page = QWidget()   # 레이어: 배경지도 · 행정경계 (누구나) + VWorld 주제도
        lv = QVBoxLayout(page)
        lv.setContentsMargins(0, 4, 0, 0)
        lv.addWidget(lbl('배경지도 · 행정경계'))
        h = QHBoxLayout()
        for name, items, fn in (('배경지도 추가', [n for n, _ in BASEMAPS], basemap), ('행정경계 추가', [n + ' 경계' for n, _ in bounds.LEVELS], boundary)):
            b = QPushButton(name)
            m = QMenu(b)
            for i, n in enumerate(items):
                m.addAction(swatch(SWATCH[i]) if fn is basemap else QIcon(), n, lambda i=i, fn=fn: fn(iface, i))
            b.setMenu(m)
            h.addWidget(b, 1)
        lv.addLayout(h)
        lv.addWidget(lbl('VWorld 주제도'))
        self.vw = vworld.VwTab(iface)
        self.vw.layout().setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.vw, 1)
        self.stack.addWidget(page)
        self.stack.addWidget(scroll(self.settings))
        self.settings.on_plan = self.on_plan
        self.topLevelChanged.connect(self.floated)
        self.visibilityChanged.connect(lambda on: on or self.release())
        self.floated(self.isFloating())
        self.land_cols()
        self.setWidget(w)
        QgsProject.instance().layersRemoved.connect(self.sync)   # 레이어를 지우거나 다른 프로젝트를 열면 목록도 맞춤
        QgsProject.instance().readProject.connect(self.sync)
        self.refresh()

    def go_ui(self, on):
        self.go.setChecked(on)
        self.go.setText('지도를 누르세요 · 끄기 Esc' if on else '지도에서 식별 시작')

    def release(self, keep=-1):
        """지도 도구 끄기 (손 커서로) · keep: 지금 화면 도구는 둠 (0 식별 · 2 분석)"""
        if keep != 0:
            release(self.iface, self.tool)
        if keep != 2:
            release(self.iface, self.biz.tool)

    def goto(self, i):
        self.tabgrp.button(i).setChecked(True)
        self.stack.setCurrentIndex(i)
        self.head.setText(PAGES[i] + (f' {self.n:,}' if i == 0 and self.n else ''))
        self.release(i)   # 다른 화면으로 가면 그 화면 도구는 끔

    def toggle_float(self):
        if self.isFloating():
            self.setAllowedAreas(Qt.AllDockWidgetAreas)
            self.setFloating(False)
        else:
            self.setFloating(True)

    def floated(self, on):
        """빼 둔 패널은 옮겨도 가장자리에 붙지 않게 (되돌리기는 [넣기])"""
        self.setAllowedAreas(Qt.NoDockWidgetArea if on else Qt.AllDockWidgetAreas)
        self.dockb.setIcon(dock_icon(on))
        self.dockb.setToolTip('패널 넣기 (원래 자리로)' if on else '패널 빼기 (따로 떠 있는 창으로)')

    def find(self):
        """검색칸: 좌표면 그 자리 식별, 아니면 좌표랩 주소 검색 (여러 개면 골라서)"""
        t = self.q.text().strip()
        m = re.fullmatch(r'(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)', t)
        if m:
            a, b = float(m[1]), float(m[2])
            lon, lat = (a, b) if abs(a) > 90 else (b, a)   # 위도, 경도 순이 보통 · 경도가 먼저면 바꿈
            zoom_to(self.iface, lon, lat)
            highlight(self.iface, *utmk(lon, lat))
            return self.identify(lon, lat)
        if len(t) < 2:
            return
        api.call_async('/api/search?q=' + QUrl.toPercentEncoding(t[:100]).data().decode(), None, self.found)

    def found(self, r, err):
        rows = [x for x in (r.get('results') or [])[:10] if x.get('lon') is not None] if not err else []
        if not rows:
            return self.iface.messageBar().pushMessage('좌표랩', err or f'검색 결과 없음 · {self.q.text().strip()}', Qgis.Warning, 4)
        if len(rows) == 1:
            return self.choose(rows[0])
        m = QMenu(self)
        for x in rows:
            t = x.get('road_addr') or x.get('jibun_addr') or x.get('bld_nm') or ''
            m.addAction(short(t) + (f"  ·  {x['bld_nm']}" if x.get('bld_nm') and x['bld_nm'] not in t else ''), lambda x=x: self.choose(x))
        m.exec_(self.q.mapToGlobal(QPoint(0, self.q.height())))

    def choose(self, x):
        """검색 결과 → 확대 · 필지 강조 · 식별 목록에 추가 (주소는 검색 결과 그대로라 사용량 없음)"""
        lon, lat = x['lon'], x['lat']
        xy = (x['cx'], x['cy']) if x.get('cx') is not None else (x['x'], x['y']) if x.get('x') is not None else utmk(lon, lat)
        zoom_to(self.iface, lon, lat)
        highlight(self.iface, *xy)
        self.identify(lon, lat, {'road_addr': x.get('road_addr'), 'jibun_addr': x.get('jibun_addr'), 'bld_nm': x.get('bld_nm'), 'zip': x.get('zip'), 'level': '검색'}, xy)

    def identify(self, lon, lat, g=None, xy=None):
        """점 찍고 → 주소 (g 가 있으면 그대로) · 건축물대장 요약 · 토지 정보 ([토지 정보] 켜면) 를 응답 오는 대로 채움"""
        self.show()
        self.raise_()
        self.goto(0)
        fid = self.add_point(lon, lat, WAIT if g or self.lookup.isChecked() else XY)
        x, y = xy or utmk(lon, lat)
        api.call_async(f'/api/parcel?x={x:.1f}&y={y:.1f}&b=1', None, lambda r, err: self.fill_bld(fid, r, err))   # 사용량 없음
        if self.land.isChecked():
            api.call_async('/api/land', {'points': [[round(x, 1), round(y, 1)]]}, lambda r, err: self.fill_land(fid, r, err))
        if g:
            return self.fill(fid, g)
        if not self.lookup.isChecked():
            return

        def done(r, err):
            res = None if err else ((r.get('results') or [None])[0] or {})
            if res and res.get('level') != '실패':
                QApplication.clipboard().setText(res.get('road_addr') or res.get('jibun_addr') or '')
            self.fill(fid, res, err)
            self.settings.later.start()
        api.call_async('/api/nearby', {'points': [[round(lon, 7), round(lat, 7)]], 'radius': int(api.setting('radius', 300))}, done)

    def fill_bld(self, fid, r, err):
        lyr = self.layer()
        if err or not lyr or fid is None or not lyr.getFeature(fid).isValid():
            return
        lyr.dataProvider().changeAttributeValues({fid: {lyr.fields().indexOf('건축물대장'): bld_text(r.get('bld'))}})
        self.refresh()

    def row_menu(self, pos):
        r = self.table.rowAt(pos.y())
        if r < 0:
            return
        self.table.setCurrentCell(r, 1)
        m = QMenu(self)
        for n in ('이 위치로 확대', '도로명 복사', '지번 복사', '좌표 복사', None, '로드뷰', '카카오맵', '토지이음', '세움터', None, '삭제'):
            if n is None:
                m.addSeparator()
            else:
                m.addAction(n, lambda n=n: self.act('확대' if n == '이 위치로 확대' else n))
        m.exec_(self.table.viewport().mapToGlobal(pos))

    def sync(self, *_):
        self.refresh()

    def on_plan(self, r):
        p = r.get('plan')
        self.chip.setText(('BASIC' if p == 'basic' else 'PRO' if p == 'pro' else '무료 회원') if r.get('key') else '체험판')
        left = max(0, int(r.get('limit') or 0) - int(r.get('used') or 0))
        self.plan.setText(f'잔여 {left:,}건' + (f" · 분석 {max(0, r['ana_limit'] - int(r.get('ana') or 0))}회" if r.get('ana_limit') else '') if r else '')
        self.biz.sync()

    def layer(self, make=False):
        for lyr in QgsProject.instance().mapLayers().values():
            if lyr.customProperty(TAG) and lyr.providerType() == 'memory':   # 파일로 저장한 것(SHP 는 한글 칸 이름이 잘림)은 새로 만듦
                i = lyr.fields().indexOf('찍은시각')   # 0.5.0 이하에서 만든 레이어
                if i >= 0:
                    lyr.dataProvider().renameAttributes({i: '식별일시'})
                    lyr.updateFields()
                    if lyr.name() == '좌표랩 찍은 곳':
                        lyr.setName(NAME)
                miss = [QgsField(n, t) for n, t in FIELDS if lyr.fields().indexOf(n) < 0]   # 0.7 이하 레이어: 토지 정보 칸 추가
                if miss:
                    lyr.dataProvider().addAttributes(miss)
                    lyr.updateFields()
                return lyr
        if not make:
            return None
        lyr = QgsVectorLayer('Point?crs=EPSG:4326', NAME, 'memory')
        lyr.dataProvider().addAttributes([QgsField(n, t) for n, t in FIELDS])
        lyr.updateFields()
        lyr.setCustomProperty(TAG, True)
        lyr.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple({'name': 'circle', 'color': '#e5484d', 'outline_color': '#ffffff', 'outline_width': '0.5', 'size': '5'})))
        lab = QgsPalLayerSettings()
        lab.fieldName = '번호'
        lab.placement = QgsPalLayerSettings.OverPoint
        fmt = QgsTextFormat()
        fmt.setColor(QColor('#ffffff'))
        fmt.setSize(7.5)
        font = fmt.font()
        font.setBold(True)
        fmt.setFont(font)
        lab.setFormat(fmt)
        lyr.setLabeling(QgsVectorLayerSimpleLabeling(lab))
        lyr.setLabelsEnabled(True)
        QgsProject.instance().addMapLayer(lyr)
        return lyr

    def add_point(self, lon, lat, how):
        """누르자마자 점부터 찍고 fid 를 돌려줌 → 주소는 응답이 오면 fill"""
        lyr = self.layer(True)
        f = QgsFeature(lyr.fields())
        n = max([x['번호'] or 0 for x in lyr.getFeatures()] or [0]) + 1
        for k, v in (('번호', n), ('찾은방식', how), ('경도', round(lon, 7)), ('위도', round(lat, 7)), ('식별일시', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))):
            f.setAttribute(k, v)
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(lon, lat)))
        ok, out = lyr.dataProvider().addFeatures([f])
        lyr.triggerRepaint()
        fid = out[0].id() if ok and out else None
        self.refresh(fid)
        return fid

    def fill(self, fid, g, err=None):
        lyr = self.layer()
        if not lyr or fid is None or not lyr.getFeature(fid).isValid():
            return   # 그새 지운 점
        idx = lyr.fields().indexOf
        if err:
            vals = {idx('찾은방식'): '오류', idx('건물명'): err}
        elif not g or g.get('level') == '실패':
            vals = {idx('찾은방식'): '실패'}
        else:
            vals = {idx('도로명주소'): g.get('road_addr') or '', idx('지번'): g.get('jibun_addr') or '', idx('건물명'): g.get('bld_nm') or '',
                    idx('우편번호'): g.get('zip') or '', idx('찾은방식'): g.get('level') or '', idx('거리_m'): round(g.get('distance_m') or 0, 1)}
        lyr.dataProvider().changeAttributeValues({fid: vals})
        lyr.triggerRepaint()
        self.refresh()

    def fill_land(self, fid, r, err):
        """토지 정보 응답 → 용도지역 · 지목 · 면적 · 공시지가 · 지역지구 · PNU"""
        lyr = self.layer()
        if not lyr or fid is None or not lyr.getFeature(fid).isValid():
            return
        r = {} if err else ((r.get('results') or [{}])[0] or {})
        idx = lyr.fields().indexOf
        vals = {idx('용도지역'): err or r.get('error') or r.get('use') or '', idx('지목'): r.get('jimok') or '', idx('면적_㎡'): r.get('area'),
                idx('공시지가'): r.get('price'), idx('기준년도'): r.get('year') or '', idx('지역지구'): ' · '.join(r.get('zones') or []), idx('PNU'): r.get('pnu') or ''}
        lyr.dataProvider().changeAttributeValues({fid: vals})
        self.refresh()

    def land_cols(self):
        on = self.land.isChecked()
        for c in LANDCOLS:
            self.table.setColumnHidden(c, not on)
        self.table.setColumnHidden(3, on)   # 토지 정보를 켜면 「매칭」 대신 용도지역 · 공시지가

    def cur_fid(self):
        r = self.table.currentRow()
        it = self.table.item(r, 0) if r >= 0 else None
        return it.data(Qt.UserRole) if it else None

    def refresh(self, fid=None):
        lyr = self.layer()
        feats = list(lyr.getFeatures()) if lyr else []
        if fid is None:
            fid = self.cur_fid()
        t = self.table
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(len(feats))
        for r, f in enumerate(feats):
            how = val(f, '찾은방식')
            addr = short(val(f, '도로명주소') or val(f, '지번')) if how not in NOADDR else f"{f['위도']:.5f}, {f['경도']:.5f}"
            n = Num(str(f['번호']))
            n.setData(Qt.UserRole, f.id())
            n.setData(Qt.UserRole + 1, f['번호'])
            n.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            rv = QTableWidgetItem(QgsApplication.getThemeIcon('/mActionZoomIn.svg'), '')
            rv.setToolTip('그 자리로 확대')
            bld = QTableWidgetItem('' if how == '오류' else val(f, '건물명'))
            bld.setForeground(QColor('#777'))
            pr = Num(f'{f["공시지가"]:,.0f}' if val(f, '공시지가') != '' else '')
            pr.setData(Qt.UserRole + 1, f['공시지가'] if val(f, '공시지가') != '' else -1)
            pr.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            for c, it in enumerate((n, QTableWidgetItem(addr), bld, QTableWidgetItem(how), QTableWidgetItem(val(f, '용도지역')), pr, rv)):
                t.setItem(r, c, it)
        t.setSortingEnabled(True)
        row = next((r for r in range(t.rowCount()) if t.item(r, 0).data(Qt.UserRole) == fid), 0 if feats else -1)
        if row >= 0:
            t.setCurrentCell(row, 1)
            t.scrollToItem(t.item(row, 0))
        t.blockSignals(False)
        self.n = len(feats)
        if self.stack.currentIndex() == 0:
            self.goto(0)
        self.show_cur()

    def cur(self):
        lyr, fid = self.layer(), self.cur_fid()
        f = lyr.getFeature(fid) if lyr and fid is not None else None
        return f if f and f.isValid() else None   # 속성 테이블에서 지운 점

    def show_cur(self):
        f = self.cur()
        for b in self.btns:
            b.setEnabled(bool(f))
        if not f:
            return self.card.setText('<span style="color:#6b7380">위 검색칸에 주소 · 지번 · 좌표를 넣거나 [지도에서 식별 시작]을 누르고 지도를 누르세요</span>')
        self.layer().selectByIds([f.id()])
        how = val(f, '찾은방식')
        kv = [('지번', short(val(f, '지번'))), ('건물명', val(f, '건물명')) if how != '오류' else ('오류', val(f, '건물명')),
              ('정확도', f"{how} · {f['거리_m']:,.0f}m" if val(f, '거리_m') != '' else how), ('좌표', f"{f['위도']:.6f}, {f['경도']:.6f}"),
              ('용도지역', val(f, '용도지역')), ('지목 · 면적', ' · '.join(v for v in (val(f, '지목'), f"{f['면적_㎡']:,.1f}㎡" if val(f, '면적_㎡') != '' else '') if v)),
              ('공시지가', f"{f['공시지가']:,.0f}원/㎡ ({val(f, '기준년도')})" if val(f, '공시지가') != '' else ''),
              ('지역지구', (lambda z: ' · '.join(z[:3]) + (f' 외 {len(z) - 3}' if len(z) > 3 else ''))(val(f, '지역지구').split(' · ')) if val(f, '지역지구') else ''),
              ('건축물대장', val(f, '건축물대장'))]
        title = short(val(f, '도로명주소') or val(f, '지번')) or how
        self.card.setText(f"<b style='font-size:13px'>{f['번호']} · {html.escape(title)}</b><table style='margin-top:4px'>"
                          + ''.join(f"<tr><td style='color:#777;padding-right:8px'>{k}</td><td>{html.escape(str(v))}</td></tr>" for k, v in kv if v != '') + '</table>')

    def save_xlsx(self, lyr):
        """[엑셀 저장] (로그인): 식별 결과 전부 + 시트 「요약」(용도지역별 필지 수 · 면적 · 평균 공시지가)"""
        if not self.settings.logged_in():
            return self.iface.messageBar().pushMessage('좌표랩', '엑셀 저장 · 로그인(무료 회원) 필요 · [설정]에 API 키 입력 · [전체 복사]는 누구나', Qgis.Warning, 5)
        rows = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0) if lyr else []
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(self, '엑셀 저장', os.path.join(api.folder(), f"{NAME}_{datetime.now():%Y%m%d}.xlsx"), 'Excel (*.xlsx)')
        if not path:
            return
        num = {'번호': None, '거리_m': '#,##0.0', '경도': '0.000000', '위도': '0.000000', '면적_㎡': '#,##0.0', '공시지가': '#,##0'}
        cell = lambda x, n: x[n] if val(x, n) != '' and n in num else val(x, n)
        data = [[cell(x, n) for n, _ in FIELDS] for x in rows]
        grp = {}
        for x in rows:
            k = val(x, '용도지역') or '(없음)'
            g = grp.setdefault(k, [0, 0.0, []])
            g[0] += 1
            g[1] += x['면적_㎡'] if val(x, '면적_㎡') != '' else 0
            if val(x, '공시지가') != '':
                g[2].append(x['공시지가'])
        summ = [[k, g[0], round(g[1], 1), round(sum(g[2]) / len(g[2])) if g[2] else None] for k, g in sorted(grp.items(), key=lambda kv: -kv[1][0])]
        try:
            xlsx.write(path, [('식별 결과', [n for n, _ in FIELDS], data, [num.get(n) for n, _ in FIELDS]),
                              ('요약', ['용도지역', '필지 수', '면적 합_㎡', '평균 공시지가'], summ, [None, '#,##0', '#,##0.0', '#,##0'])])
        except OSError as e:
            return QMessageBox.warning(self, '좌표랩', f'저장 실패 · {e}\n(엑셀에서 열려 있으면 닫고 다시)')
        self.iface.messageBar().pushMessage('좌표랩', f'{len(rows)}건 엑셀 저장 · {path}', Qgis.Success, 5)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def act(self, name):
        f, lyr = self.cur(), self.layer()
        if name == '전체 복사':
            rows = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0) if lyr else []
            txt = '\n'.join(['\t'.join(n for n, _ in FIELDS)] + ['\t'.join(str(val(x, n)) for n, _ in FIELDS) for x in rows])
            QApplication.clipboard().setText(txt)
            return self.iface.messageBar().pushMessage('좌표랩', f'{len(rows)}건 복사 (엑셀 붙여 넣기)', Qgis.Success, 4)
        if name == '엑셀 저장':
            return self.save_xlsx(lyr)
        if name == '전체 삭제':
            if lyr and QMessageBox.question(self, '좌표랩', f'식별 결과 {lyr.featureCount()}건 전체 삭제?') == QMessageBox.Yes:
                lyr.dataProvider().truncate()
                lyr.triggerRepaint()
                self.refresh()
            return
        if not f:
            return
        lat, lon = f['위도'], f['경도']
        if name.endswith('복사'):
            QApplication.clipboard().setText({'도로명 복사': val(f, '도로명주소') or val(f, '지번'), '지번 복사': val(f, '지번'), '좌표 복사': f'{lat:.6f}, {lon:.6f}'}[name])
            self.iface.messageBar().pushMessage('좌표랩', '복사됨', Qgis.Success, 2)
        elif name == '확대':
            zoom_to(self.iface, lon, lat)
        elif name == '세움터':   # 주소를 복사해 두고 세움터 건축물대장 발급 화면 (로그인 · 비회원 선택 뒤 주소 검색에 붙여 넣기)
            QApplication.clipboard().setText(val(f, '도로명주소') or val(f, '지번'))
            QDesktopServices.openUrl(QUrl(SEUM))
            self.iface.messageBar().pushMessage('좌표랩', '세움터 건축물대장 발급 화면을 열고 주소를 복사했어요 · 로그인(또는 비회원) 뒤 주소 검색에 Ctrl+V', Qgis.Info, 6)
        elif name == '로드뷰':
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/roadview/{lat},{lon}' if in_korea(lat, lon) else
                                          f'https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lon}'))   # 국외 = 구글 스트리트뷰
        elif name == '토지이음':
            if not val(f, 'PNU'):
                return self.iface.messageBar().pushMessage('좌표랩', 'PNU 없음 · [토지 정보] 켜고 다시 식별', Qgis.Info, 4)
            QDesktopServices.openUrl(QUrl(EUM.format(val(f, 'PNU'))))
        elif name == '카카오맵' and not in_korea(lat, lon):
            QDesktopServices.openUrl(QUrl(f'https://www.google.com/maps/search/?api=1&query={lat},{lon}'))
        elif name == '카카오맵':
            nm = ((val(f, '건물명') if val(f, '찾은방식') != '오류' else '') or short(val(f, '도로명주소')) or '좌표랩').replace(',', ' ')
            nm = QUrl.toPercentEncoding(nm).data().decode()
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/map/{nm},{lat},{lon}'))
        elif name == '삭제':
            lyr.dataProvider().deleteFeatures([f.id()])
            lyr.triggerRepaint()
            self.refresh(-1)


class Pick(QgsMapToolEmitPoint):
    """[지도에서 식별]: 누르자마자 점을 표시하고, 주소는 화면을 멈추지 않고 받아 와서 채움. 「주소」를 끄면 점만 (사용량 없음) · Esc 로 끔"""

    def __init__(self, iface, action):
        super().__init__(iface.mapCanvas())
        self.iface = iface
        self.panel = None
        self.setAction(action)
        self.canvasClicked.connect(self.hit)

    def hit(self, point, button):
        canvas = self.iface.mapCanvas()
        p = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem('EPSG:4326'), QgsProject.instance()).transform(point)
        self.panel.identify(p.x(), p.y())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            release(self.iface, self)


class CoordLab:
    def __init__(self, iface):
        self.iface = iface
        self.provider = self.search = self.action = self.drop = None

    def initProcessing(self):
        self.provider = Provider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        self.search = Search(self.iface)
        self.iface.registerLocatorFilter(self.search)
        win = self.iface.mainWindow()
        self.pick = QAction(QIcon(PIN), '지도에서 식별', win)
        self.pick.setCheckable(True)
        self.pick.setToolTip('지도 클릭 → 그 자리 주소 · 「좌표랩_식별지점」에 점 추가 (Esc 로 끔)')
        self.tool = Pick(self.iface, self.pick)
        self.panel = Panel(self.iface, self.pick)
        self.tool.panel = self.panel
        self.panel.tool = self.tool
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.panel)   # 툴박스와 따로 떨어진 독립 패널
        self.panel.hide()
        self.pick.triggered.connect(lambda on: self.iface.mapCanvas().setMapTool(self.tool) if on else release(self.iface, self.tool))
        self.pick.toggled.connect(lambda on: on and (self.panel.show(), self.panel.raise_(), self.panel.goto(0)))
        self.action = self.panel.toggleViewAction()   # 도구 모음에는 이 아이콘 하나만 (누르면 패널 열고 닫기)
        self.action.setIcon(QIcon(ICON))
        self.action.setText('좌표랩 패널')
        self.action.setToolTip('좌표랩 · 식별 · 레이어 · 분석 · 지오코딩')
        self.iface.addPluginToMenu('좌표랩', self.action)
        self.iface.addPluginToMenu('좌표랩', self.pick)
        self.bar = self.iface.addToolBar('좌표랩')
        self.bar.setObjectName('CoordLabToolbar')
        self.bar.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.bar.addAction(self.action)
        self.drop = Drop(self.open_file)
        self.iface.registerCustomDropHandler(self.drop)
        self.help = QAction('도움말', win)
        self.help.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(api.SITE + '/help.html#qgis')))
        self.iface.addPluginToMenu('좌표랩', self.help)

    def open_file(self, path):
        """지도에 끌어 놓은 엑셀 · CSV → 패널 [지오코딩] 화면"""
        self.panel.show()
        self.panel.raise_()
        self.panel.goto(1)
        self.panel.geo.load(path)

    def unload(self):
        try:
            QgsProject.instance().layersRemoved.disconnect(self.panel.sync)
            QgsProject.instance().readProject.disconnect(self.panel.sync)
        except TypeError:
            pass
        self.panel.vw.unload()
        QgsApplication.processingRegistry().removeProvider(self.provider)
        self.iface.deregisterLocatorFilter(self.search)
        self.iface.removePluginMenu('좌표랩', self.action)
        self.panel.release()
        self.iface.removePluginMenu('좌표랩', self.pick)
        self.bar.deleteLater()
        self.iface.removeDockWidget(self.panel)
        self.panel.deleteLater()
        self.iface.removePluginMenu('좌표랩', self.help)
        self.iface.unregisterCustomDropHandler(self.drop)
        clear_band(self.iface.mapCanvas())
