"""좌표랩 QGIS 플러그인: 프로세싱 도구 · 검색창(zl) · 좌표랩 패널"""
import html
import os
from datetime import datetime

from qgis.core import (NULL, Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsField, QgsGeometry, QgsLocatorFilter,
                       QgsLocatorResult, QgsMarkerSymbol, QgsPalLayerSettings, QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle, QgsSingleSymbolRenderer,
                       QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.gui import QgsMapToolEmitPoint, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QStandardPaths, Qt, QTimer, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import (QAbstractItemView, QAction, QApplication, QCheckBox, QDockWidget, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                                 QFileDialog, QMenu, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
                                 QVBoxLayout, QWidget)

from . import api, bounds, xlsx
from .algs import Provider

ICON = os.path.join(os.path.dirname(__file__), 'icon.png')
PIN = os.path.join(os.path.dirname(__file__), 'pick.svg')
VW = 'https://xdworld.vworld.kr/2d/{}/service/{{z}}/{{x}}/{{y}}.{}'
BASEMAPS = [('브이월드 기본', [('Base', 'png', 19)]), ('브이월드 위성', [('Satellite', 'jpeg', 19)]),
            ('브이월드 위성 + 이름', [('Satellite', 'jpeg', 19), ('Hybrid', 'png', 19)]), ('브이월드 회색', [('white', 'png', 18)]),
            ('브이월드 야간', [('midnight', 'png', 18)]), ('OpenStreetMap', [('https://tile.openstreetmap.org/{z}/{x}/{y}.png', '', 19)])]
BASE = 'coordlab_base'


def in_korea(lat, lon):
    return 33 <= lat <= 39 and 124 <= lon <= 132


def basemap(iface, i):
    """배경지도 (키 없는 타일): 레이어 맨 아래에 · 이미 깐 좌표랩 배경지도는 바꿔 끼움 · i=None 이면 끄기"""
    prj, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
    empty = not prj.mapLayers()
    prj.removeMapLayers([l.id() for l in prj.mapLayers().values() if l.customProperty(BASE)])
    if i is None:
        return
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


def boundary(iface, panel, level):
    """[배경지도 ▾] › 경계 (PRO): 지금 화면에 걸친 경계만 「좌표랩_경계 · 읍면동」으로 (배경지도 바로 위) · level=None 이면 끄기"""
    prj, root = QgsProject.instance(), QgsProject.instance().layerTreeRoot()
    if level is not None and not panel.settings.pro:
        return iface.messageBar().pushMessage('좌표랩', '행정구역 경계 · PRO 전용 (설정 탭에서 요금제 확인)', Qgis.Warning, 5)
    prj.removeMapLayers([l.id() for l in prj.mapLayers().values() if l.customProperty(bounds.TAG) is not None])
    if level is None:
        return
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
            res.userData = [r['lon'], r['lat']]
            self.resultFetched.emit(res)

    def triggerResult(self, result):
        lon, lat = result.userData
        canvas = self.iface.mapCanvas()
        tr = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), canvas.mapSettings().destinationCrs(), QgsProject.instance())
        p = tr.transform(QgsPointXY(lon, lat))
        q = tr.transform(QgsPointXY(lon + .0015, lat + .0012))   # 반경 약 130m (어느 좌표계든)
        d = max(abs(q.x() - p.x()), abs(q.y() - p.y()))
        canvas.setExtent(QgsRectangle(p.x() - d, p.y() - d, p.x() + d, p.y() + d))
        canvas.refresh()
        canvas.flashGeometries([QgsGeometry.fromPointXY(p)])


FIELDS = [('번호', QVariant.Int), ('도로명주소', QVariant.String), ('지번', QVariant.String), ('건물명', QVariant.String), ('우편번호', QVariant.String),
          ('찾은방식', QVariant.String), ('거리_m', QVariant.Double), ('경도', QVariant.Double), ('위도', QVariant.Double), ('식별일시', QVariant.String),
          ('용도지역', QVariant.String), ('지목', QVariant.String), ('면적_㎡', QVariant.Double), ('공시지가', QVariant.Double), ('기준년도', QVariant.String),
          ('지역지구', QVariant.String), ('PNU', QVariant.String)]   # 용도지역부터: 토지 정보 (PRO)
UTMK = QgsCoordinateReferenceSystem('EPSG:5179')
EUM = 'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu={}&mode=search&isNoScr=script&selGbn=umd'
TAG = 'coordlab_pick'   # 이 표시가 붙은 레이어 하나에 계속 쌓음
NAME = '좌표랩_식별지점'
WAIT = '조회 중…'
XY = '좌표만'          # 주소 검색을 끄고 찍은 점 (사용량 없음)
NOADDR = (WAIT, XY, '오류', '실패')
COLS = ['#', '주소', '건물명', '매칭', '용도지역', '공시지가', '']
RV = len(COLS) - 1   # ⊕ 로드뷰 칸
LANDCOLS = (4, 5)


def short(addr):
    """시 · 도 · 시군구를 떼고 짧게: '경기도 성남시 분당구 판교역로 166' → '판교역로 166' (세종처럼 시군구가 없어도 됨)"""
    w = (addr or '').split()[1:]
    while len(w) > 2 and w[0][-1] in '시군구':
        w = w[1:]
    return ' '.join(w) or addr or ''


def val(f, n):
    v = f[n]
    return '' if v is None or v == NULL else v


class Num(QTableWidgetItem):
    """번호 칸은 숫자로 정렬 (글자 정렬이면 10 이 2 보다 앞)"""

    def __lt__(self, other):
        return (self.data(Qt.UserRole + 1) or 0) < (other.data(Qt.UserRole + 1) or 0)


class SettingsBox(QWidget):
    """설정 탭: 바꾸는 즉시 저장 (확인 버튼 없음)"""

    def __init__(self, corner):
        super().__init__()
        self.corner = corner   # 탭 줄 오른쪽 「잔여 9,726」
        self.pro = False       # 요금제 PRO 면 토지 정보 · 엑셀 저장 · 경계
        self.on_plan = lambda pro: None
        v = QVBoxLayout(self)
        f = QFormLayout()
        v.addLayout(f)
        self.key = QLineEdit(api.setting('key'))
        self.key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.key.setPlaceholderText('미입력 시 체험판')
        self.key.setToolTip('내 계정 › API 키 붙여 넣기. 비우면 이 PC 체험 10,000건')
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
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(6)
        f.addRow('', self.bar)
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(QgsCoordinateReferenceSystem(api.setting('crs', 'EPSG:4326')))
        self.crs.crsChanged.connect(lambda c: api.set_setting('crs', c.authid() or 'EPSG:4326'))
        self.crs.setToolTip('처리 도구 결과의 기본 좌표계')
        f.addRow('좌표계', self.crs)
        self.radius = QSpinBox()
        self.radius.setRange(1, 5000)
        self.radius.setSuffix(' m')
        self.radius.setValue(int(api.setting('radius', 300)))
        self.radius.valueChanged.connect(lambda v: api.set_setting('radius', v))
        self.radius.setToolTip('건물 위가 아니면 이 반경 안 가장 가까운 건물 주소 (없으면 실패)')
        f.addRow('검색 반경', self.radius)
        self.prolist = QLabel()
        self.prolist.setOpenExternalLinks(True)
        self.prolist.setWordWrap(True)
        f.addRow('PRO 기능', self.prolist)
        links = QLabel(f'<a href="{api.SITE}/">내 계정</a> · <a href="{api.SITE}/help.html#qgis">도움말</a> · <a href="mailto:reducelab@naver.com">문의</a>'
                       f'<span style="color:#888"> · v{VERSION}</span>')
        links.setOpenExternalLinks(True)
        v.addWidget(links)
        v.addStretch(1)
        self.later = QTimer(self)   # 연달아 찍을 때는 마지막에 한 번만 사용량을 다시 물음
        self.later.setSingleShot(True)
        self.later.setInterval(1500)
        self.later.timeout.connect(self.check)
        self.check()

    def save_key(self):
        if self.key.text().strip() != api.setting('key'):
            api.set_setting('key', self.key.text().strip())
            self.check()

    def check(self):
        self.used.setText('조회 중…')
        api.call_async('/api/license', None, self.show_usage)

    def show_usage(self, r, err):
        self.pro = not err and r.get('plan') == 'pro'
        state = '<span style="color:#16a34a">사용 가능</span>' if self.pro else f'<a href="{api.SITE}/login.html">🔒 PRO 신청</a>'
        self.prolist.setText('<br>'.join(f'{n} · {state}' for n in ('토지 정보 (패널 · 5번)', '엑셀 저장', '행정구역 경계 (메뉴 · 6번)', '3번 사각형 · 폴리곤 범위')))
        self.on_plan(self.pro)
        if err:
            self.corner.setText('')
            return self.used.setText(f'연결 실패 · {err}')
        used, lim = int(r.get('used') or 0), int(r.get('limit') or 0)
        self.used.setText(api.plan_text(r))
        self.corner.setText(f'잔여 {max(0, lim - used):,}')
        self.bar.setMaximum(max(lim, 1))
        self.bar.setValue(min(used, lim))


class Panel(QDockWidget):
    """「좌표랩」 패널: [주소 식별] · 식별 결과 표 · 설정 (식별 결과 = 「좌표랩_식별지점」 점 레이어)"""

    def __init__(self, iface, pick):
        super().__init__('좌표랩', iface.mainWindow())
        self.setObjectName('CoordLabPanel')
        self.iface = iface
        w = QWidget()
        v = QVBoxLayout(w)
        h = QHBoxLayout()
        tb = QToolButton()
        tb.setDefaultAction(pick)   # 메뉴의 [주소 식별]과 같이 켜지고 꺼짐
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        tb.setMinimumHeight(30)
        h.addWidget(tb, 1)
        self.lookup = QCheckBox('주소 검색')
        self.lookup.setToolTip('끄면 점 · 좌표 · 로드뷰만 (사용량 0, 키 불필요)')
        self.lookup.setChecked(api.setting('lookup', 'true') != 'false')
        self.lookup.toggled.connect(lambda on: api.set_setting('lookup', 'true' if on else 'false'))
        h.addWidget(self.lookup)
        self.land = QCheckBox('토지 정보')
        self.land.setToolTip('PRO · 식별할 때 용도지역 · 공시지가 · 지목 · 면적도 (그 자리 필지)')
        self.land.setChecked(api.setting('land', 'false') == 'true')
        self.land.setEnabled(False)   # 요금제 확인 뒤 PRO 면 켬
        self.land.toggled.connect(lambda on: (api.set_setting('land', 'true' if on else 'false'), self.land_cols()))
        h.addWidget(self.land)
        bm = QToolButton()
        bm.setText('배경지도')
        bm.setToolTip('키 없이 타일 배경지도 · 레이어 맨 아래에')
        bm.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(bm)
        for i, (name, _) in enumerate(BASEMAPS):
            m.addAction(name, lambda i=i: basemap(iface, i))
            if i == len(BASEMAPS) - 2:
                m.addSeparator()
        m.addSeparator()
        m.addAction('배경지도 끄기', lambda: basemap(iface, None))
        m.addSeparator()
        m.addSection('경계 · 지금 화면 범위 (PRO)')
        for i, (name, _) in enumerate(bounds.LEVELS):
            m.addAction(name + ' 경계', lambda i=i: boundary(iface, self, i))
        m.addAction('경계 끄기', lambda: boundary(iface, self, None))
        bm.setMenu(m)
        h.addWidget(bm)
        v.addLayout(h)
        self.tabs = QTabWidget()
        corner = QLabel()
        corner.setStyleSheet('color:#777;padding:0 4px')
        self.tabs.setCornerWidget(corner)
        v.addWidget(self.tabs, 1)

        page = QWidget()
        pv = QVBoxLayout(page)
        pv.setContentsMargins(4, 6, 4, 4)
        self.card = QLabel()
        self.card.setWordWrap(True)
        self.card.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card.setStyleSheet('QLabel{background:#fff;border:1px solid #cfd6de;border-radius:4px;padding:8px}')
        pv.addWidget(self.card)
        self.btns = []
        for row in (('도로명 복사', '지번 복사', '좌표 복사'), ('로드뷰', '카카오맵', '토지이음', '삭제')):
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
        self.table.horizontalHeaderItem(RV).setToolTip('로드뷰')
        self.table.sortItems(int(api.setting('sortcol', 0)), Qt.SortOrder(int(api.setting('sortord', 0))))
        self.table.setSortingEnabled(True)   # 머리글 클릭 = 정렬 ▲▼
        hd.sortIndicatorChanged.connect(lambda c, o: (api.set_setting('sortcol', c), api.set_setting('sortord', int(o))))
        self.table.currentCellChanged.connect(lambda *_: self.show_cur())
        self.table.cellClicked.connect(lambda r, c: c == RV and self.act('로드뷰'))
        self.table.cellDoubleClicked.connect(lambda *_: self.act('로드뷰'))
        pv.addWidget(self.table, 1)
        h = QHBoxLayout()
        for name in ('전체 복사', '엑셀 저장', '전체 삭제'):
            b = QPushButton(name)
            b.clicked.connect(lambda _, n=name: self.act(n))
            h.addWidget(b)
        pv.addLayout(h)
        self.tabs.addTab(page, '식별 결과')
        self.settings = SettingsBox(corner)
        self.settings.on_plan = lambda pro: (self.land.setEnabled(pro), self.land_cols())
        self.land_cols()
        self.tabs.addTab(self.settings, '설정')
        self.setWidget(w)
        QgsProject.instance().layersRemoved.connect(self.sync)   # 레이어를 지우거나 다른 프로젝트를 열면 목록도 맞춤
        QgsProject.instance().readProject.connect(self.sync)
        self.refresh()

    def sync(self, *_):
        self.refresh()

    def layer(self, make=False):
        for lyr in QgsProject.instance().mapLayers().values():
            if lyr.customProperty(TAG):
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
        on = self.land.isEnabled() and self.land.isChecked()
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
            rv = QTableWidgetItem('⊕')
            rv.setForeground(QColor('#2a72c4'))
            rv.setTextAlignment(Qt.AlignCenter)
            rv.setToolTip('로드뷰')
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
        self.tabs.setTabText(0, f'식별 결과 {len(feats)}' if feats else '식별 결과')
        self.show_cur()

    def cur(self):
        lyr, fid = self.layer(), self.cur_fid()
        return lyr.getFeature(fid) if lyr and fid is not None else None

    def show_cur(self):
        f = self.cur()
        for b in self.btns:
            b.setEnabled(bool(f))
        if not f:
            return self.card.setText('식별 결과 없음 · [주소 식별] 후 지도 클릭')
        self.layer().selectByIds([f.id()])
        how = val(f, '찾은방식')
        kv = [('지번', short(val(f, '지번'))), ('건물명', val(f, '건물명')) if how != '오류' else ('오류', val(f, '건물명')),
              ('매칭', f"{how} · {f['거리_m']:,.0f}m" if val(f, '거리_m') != '' else how), ('좌표', f"{f['위도']:.6f}, {f['경도']:.6f}"),
              ('용도지역', val(f, '용도지역')), ('지목 · 면적', ' · '.join(v for v in (val(f, '지목'), f"{f['면적_㎡']:,.1f}㎡" if val(f, '면적_㎡') != '' else '') if v)),
              ('공시지가', f"{f['공시지가']:,.0f}원/㎡ ({val(f, '기준년도')})" if val(f, '공시지가') != '' else ''),
              ('지역지구', (lambda z: ' · '.join(z[:3]) + (f' 외 {len(z) - 3}' if len(z) > 3 else ''))(val(f, '지역지구').split(' · ')) if val(f, '지역지구') else '')]
        title = short(val(f, '도로명주소') or val(f, '지번')) or how
        self.card.setText(f"<b style='font-size:13px'>{f['번호']} · {html.escape(title)}</b><table style='margin-top:4px'>"
                          + ''.join(f"<tr><td style='color:#777;padding-right:8px'>{k}</td><td>{html.escape(str(v))}</td></tr>" for k, v in kv if v != '') + '</table>')

    def save_xlsx(self, lyr):
        """[엑셀 저장] (PRO): 식별 결과 전부 + 시트 「요약」(용도지역별 필지 수 · 면적 · 평균 공시지가)"""
        if not self.settings.pro:
            return self.iface.messageBar().pushMessage('좌표랩', '엑셀 저장 · PRO 전용 (설정 탭에서 요금제 확인 · [전체 복사]는 누구나)', Qgis.Warning, 5)
        rows = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0) if lyr else []
        if not rows:
            return
        d = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation) or os.path.expanduser('~')
        path, _ = QFileDialog.getSaveFileName(self, '엑셀 저장', os.path.join(d, f"{NAME}_{datetime.now():%Y%m%d}.xlsx"), 'Excel (*.xlsx)')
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
        elif name == '로드뷰':
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/roadview/{lat},{lon}' if in_korea(lat, lon) else
                                          f'https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lon}'))   # 국외 = 구글 스트리트뷰
        elif name == '토지이음':
            if not val(f, 'PNU'):
                return self.iface.messageBar().pushMessage('좌표랩', 'PNU 없음 · [토지 정보] 켜고 다시 식별 (PRO)', Qgis.Info, 4)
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
    """[주소 식별]: 누르자마자 점을 찍고, 주소는 화면을 멈추지 않고 받아 와서 채움. 「주소 검색」을 끄면 점만 (사용량 없음)"""

    def __init__(self, iface, action):
        super().__init__(iface.mapCanvas())
        self.iface = iface
        self.panel = None
        self.setAction(action)
        self.canvasClicked.connect(self.hit)

    def hit(self, point, button):
        canvas = self.iface.mapCanvas()
        p = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem('EPSG:4326'), QgsProject.instance()).transform(point)
        self.panel.show()
        self.panel.raise_()
        fid = self.panel.add_point(p.x(), p.y(), WAIT if self.panel.lookup.isChecked() else XY)
        if self.panel.land.isEnabled() and self.panel.land.isChecked():   # PRO: 그 자리 필지의 토지 정보
            u = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), UTMK, QgsProject.instance()).transform(p)
            api.call_async('/api/land', {'points': [[round(u.x(), 1), round(u.y(), 1)]]}, lambda r, err: self.panel.fill_land(fid, r, err))
        if not self.panel.lookup.isChecked():
            return

        def done(r, err):
            g = None if err else ((r.get('results') or [None])[0] or {})
            if g and g.get('level') != '실패':
                QApplication.clipboard().setText(g.get('road_addr') or g.get('jibun_addr') or '')
            self.panel.fill(fid, g, err)
            self.panel.settings.later.start()
        api.call_async('/api/nearby', {'points': [[round(p.x(), 7), round(p.y(), 7)]], 'radius': int(api.setting('radius', 300))}, done)


class CoordLab:
    def __init__(self, iface):
        self.iface = iface
        self.provider = self.search = self.action = None

    def initProcessing(self):
        self.provider = Provider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        self.search = Search(self.iface)
        self.iface.registerLocatorFilter(self.search)
        win = self.iface.mainWindow()
        self.pick = QAction(QIcon(PIN), '주소 식별', win)
        self.pick.setCheckable(True)
        self.pick.setToolTip('지도 클릭 → 주소 식별 · 「좌표랩_식별지점」에 점 추가')
        self.tool = Pick(self.iface, self.pick)
        self.panel = Panel(self.iface, self.pick)
        self.tool.panel = self.panel
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.panel)   # 툴박스와 따로 떨어진 독립 패널
        self.panel.hide()
        self.pick.triggered.connect(lambda on: self.iface.mapCanvas().setMapTool(self.tool) if on else self.iface.mapCanvas().unsetMapTool(self.tool))
        self.pick.toggled.connect(lambda on: on and (self.panel.show(), self.panel.raise_()))
        self.action = self.panel.toggleViewAction()   # 도구 모음에는 이 아이콘 하나만 (누르면 패널 열고 닫기)
        self.action.setIcon(QIcon(ICON))
        self.action.setText('좌표랩 패널')
        self.action.setToolTip('좌표랩 · 주소 식별 · 설정')
        self.iface.addPluginToMenu('좌표랩', self.action)
        self.iface.addPluginToMenu('좌표랩', self.pick)
        self.bar = self.iface.addToolBar('좌표랩')
        self.bar.setObjectName('CoordLabToolbar')
        self.bar.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.bar.addAction(self.action)
        self.help = QAction('도움말', win)
        self.help.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(api.SITE + '/help.html#qgis')))
        self.iface.addPluginToMenu('좌표랩', self.help)

    def unload(self):
        QgsApplication.processingRegistry().removeProvider(self.provider)
        self.iface.deregisterLocatorFilter(self.search)
        self.iface.removePluginMenu('좌표랩', self.action)
        self.iface.mapCanvas().unsetMapTool(self.tool)
        self.iface.removePluginMenu('좌표랩', self.pick)
        self.bar.deleteLater()
        self.iface.removeDockWidget(self.panel)
        self.panel.deleteLater()
        self.iface.removePluginMenu('좌표랩', self.help)
