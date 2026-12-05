"""좌표랩 QGIS 플러그인: 프로세싱 도구 · 검색창(zl) · 설정"""
import html
import os
from datetime import datetime

from qgis.core import (NULL, Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsField, QgsGeometry, QgsLocatorFilter,
                       QgsLocatorResult, QgsMarkerSymbol, QgsPalLayerSettings, QgsPointXY, QgsProject, QgsRectangle, QgsSingleSymbolRenderer,
                       QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.gui import QgsMapToolEmitPoint, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import (QAction, QApplication, QDialog, QDialogButtonBox, QDockWidget, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                                 QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from . import api
from .algs import Provider

ICON = os.path.join(os.path.dirname(__file__), 'icon.png')
PIN = os.path.join(os.path.dirname(__file__), 'pick.svg')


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
          ('찾은방식', QVariant.String), ('거리_m', QVariant.Double), ('경도', QVariant.Double), ('위도', QVariant.Double), ('찍은시각', QVariant.String)]
TAG = 'coordlab_pick'   # 이 표시가 붙은 레이어 하나에 계속 쌓음


def short(addr):
    """시 · 도 · 시군구를 떼고 짧게: '경기도 성남시 분당구 판교역로 166' → '판교역로 166' (세종처럼 시군구가 없어도 됨)"""
    w = (addr or '').split()[1:]
    while len(w) > 2 and w[0][-1] in '시군구':
        w = w[1:]
    return ' '.join(w) or addr or ''


class Panel(QDockWidget):
    """「좌표랩 주소」 패널: 찍은 곳 기록 = 「좌표랩 찍은 곳」 점 레이어 (패널은 레이어를 그대로 보여 줌)"""

    def __init__(self, iface):
        super().__init__('좌표랩 주소', iface.mainWindow())
        self.setObjectName('CoordLabPanel')
        self.iface = iface
        w = QWidget()
        v = QVBoxLayout(w)
        self.card = QLabel('지도를 누르면 그 자리 주소가 여기에 나오고, 「좌표랩 찍은 곳」 레이어에 점이 하나씩 쌓입니다.')
        self.card.setWordWrap(True)
        self.card.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card.setStyleSheet('QLabel{background:#fff;border:1px solid #cfd6de;border-radius:4px;padding:8px}')
        v.addWidget(self.card)
        self.btns = []
        for row in (('도로명 복사', '지번', '좌표'), ('로드뷰', '카카오맵', '이 점 지우기')):
            h = QHBoxLayout()
            for name in row:
                b = QPushButton(name)
                b.clicked.connect(lambda _, n=name: self.act(n))
                h.addWidget(b)
                self.btns.append(b)
            v.addLayout(h)
        self.btns[0].setDefault(True)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(lambda *_: self.show_cur())
        self.list.itemDoubleClicked.connect(lambda *_: self.act('로드뷰'))
        self.list.setToolTip('누르면 위에 자세히 · 두 번 누르면 로드뷰')
        v.addWidget(self.list, 1)
        h = QHBoxLayout()
        for name in ('전체 복사', '모두 지우기'):
            b = QPushButton(name)
            b.clicked.connect(lambda _, n=name: self.act(n))
            h.addWidget(b)
        v.addLayout(h)
        self.setWidget(w)
        QgsProject.instance().layersRemoved.connect(self.sync)   # 레이어를 지우거나 다른 프로젝트를 열면 목록도 맞춤
        QgsProject.instance().readProject.connect(self.sync)
        self.refresh()

    def sync(self, *_):
        self.refresh()

    def layer(self, make=False):
        for lyr in QgsProject.instance().mapLayers().values():
            if lyr.customProperty(TAG):
                return lyr
        if not make:
            return None
        lyr = QgsVectorLayer('Point?crs=EPSG:4326', '좌표랩 찍은 곳', 'memory')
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

    def add(self, g, lon, lat):
        lyr = self.layer(True)
        f = QgsFeature(lyr.fields())
        n = max([x['번호'] or 0 for x in lyr.getFeatures()] or [0]) + 1
        f.setAttributes([n, g.get('road_addr') or '', g.get('jibun_addr') or '', g.get('bld_nm') or '', g.get('zip') or '', g.get('level') or '',
                         round(g.get('distance_m') or 0, 1), round(lon, 7), round(lat, 7), datetime.now().strftime('%Y-%m-%d %H:%M:%S')])
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(lon, lat)))
        ok, out = lyr.dataProvider().addFeatures([f])
        lyr.updateExtents()
        lyr.triggerRepaint()
        self.refresh(out[0].id() if ok and out else None)

    def refresh(self, fid=None):
        lyr = self.layer()
        self.list.blockSignals(True)
        self.list.clear()
        for f in sorted(lyr.getFeatures(), key=lambda x: -(x['번호'] or 0)) if lyr else []:
            it = QListWidgetItem(f"{f['번호']}   {short(f['도로명주소'] or f['지번'] or '')}" + (f"\n      {f['건물명']}" if f['건물명'] else ''))
            it.setData(Qt.UserRole, f.id())
            self.list.addItem(it)
            if fid is None or f.id() == fid:
                fid = f.id()
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)
        self.show_cur()

    def cur(self):
        lyr, it = self.layer(), self.list.currentItem()
        return lyr.getFeature(it.data(Qt.UserRole)) if lyr and it else None

    def show_cur(self):
        f = self.cur()
        for b in self.btns:
            b.setEnabled(bool(f))
        if not f:
            return
        self.layer().selectByIds([f.id()])
        kv = [('지번', short(f['지번'] or '')), ('건물명', f['건물명']), ('우편번호', f['우편번호']),
              ('찾은방식', f"{f['찾은방식']} ({f['거리_m']:,.0f}m)" if f['거리_m'] else f['찾은방식']), ('좌표', f"{f['위도']:.6f}, {f['경도']:.6f}")]
        self.card.setText(f"<b style='font-size:13px'>{f['번호']} · {html.escape(short(f['도로명주소'] or f['지번'] or ''))}</b><table style='margin-top:4px'>"
                          + ''.join(f"<tr><td style='color:#777;padding-right:8px'>{k}</td><td>{html.escape(str(v or ''))}</td></tr>" for k, v in kv) + '</table>')

    def act(self, name):
        f, lyr = self.cur(), self.layer()
        if name == '전체 복사':
            rows = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0) if lyr else []
            txt = '\n'.join(['\t'.join(n for n, _ in FIELDS)] + ['\t'.join('' if x[n] is None or x[n] == NULL else str(x[n]) for n, _ in FIELDS) for x in rows])
            QApplication.clipboard().setText(txt)
            return self.iface.messageBar().pushMessage('좌표랩', f'{len(rows)}곳을 복사했습니다 (엑셀에 붙여 넣기)', Qgis.Success, 4)
        if name == '모두 지우기':
            if lyr and QMessageBox.question(self, '좌표랩', f'찍은 곳 {lyr.featureCount()}개를 모두 지울까요?') == QMessageBox.Yes:
                lyr.dataProvider().truncate()
                lyr.triggerRepaint()
                self.refresh()
            return
        if not f:
            return
        lat, lon = f['위도'], f['경도']
        if name in ('도로명 복사', '지번', '좌표'):
            QApplication.clipboard().setText({'도로명 복사': f['도로명주소'] or f['지번'], '지번': f['지번'], '좌표': f'{lat:.6f}, {lon:.6f}'}[name] or '')
            self.iface.messageBar().pushMessage('좌표랩', '복사했습니다', Qgis.Success, 2)
        elif name == '로드뷰':
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/roadview/{lat},{lon}'))
        elif name == '카카오맵':
            nm = QUrl.toPercentEncoding((f['건물명'] or short(f['도로명주소'] or '좌표랩')).replace(',', ' ')).data().decode()
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/map/{nm},{lat},{lon}'))
        elif name == '이 점 지우기':
            lyr.dataProvider().deleteFeatures([f.id()])
            lyr.triggerRepaint()
            self.refresh()


class Pick(QgsMapToolEmitPoint):
    """[지도에서 주소 보기]: 지도를 누르면 그 자리 건물 주소(없으면 필지 · 가까운 건물)를 「좌표랩 주소」 패널과 「좌표랩 찍은 곳」 레이어에 쌓고, 도로명주소를 복사"""

    def __init__(self, iface, action, panel):
        super().__init__(iface.mapCanvas())
        self.iface = iface
        self.panel = panel
        self.setAction(action)
        self.canvasClicked.connect(self.hit)

    def hit(self, point, button):
        canvas = self.iface.mapCanvas()
        p = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem('EPSG:4326'), QgsProject.instance()).transform(point)
        bar = self.iface.messageBar()
        try:
            g = api.call('/api/nearby', {'points': [[round(p.x(), 7), round(p.y(), 7)]], 'radius': int(api.setting('radius', 300))})['results'][0] or {}
        except api.ApiError as e:
            return bar.pushMessage('좌표랩', str(e), Qgis.Warning, 6)
        canvas.flashGeometries([QgsGeometry.fromPointXY(point)])
        if not g or g.get('level') == '실패':
            return bar.pushMessage('좌표랩', f'{p.y():.6f}, {p.x():.6f} · 정한 거리 안에 건물 · 필지가 없습니다', Qgis.Info, 6)
        QApplication.clipboard().setText(g.get('road_addr') or g.get('jibun_addr') or '')
        self.panel.show()
        self.panel.raise_()
        self.panel.add(g, p.x(), p.y())


class Settings(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('좌표랩 설정')
        self.setWindowIcon(QIcon(ICON))
        self.setMinimumWidth(460)
        f = QFormLayout()
        self.key = QLineEdit(api.setting('key'))
        self.key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.key.setPlaceholderText('비워 두면 이 PC 체험 10,000건')
        f.addRow('API 키', self.key)
        hint = QLabel('키는 좌표랩 홈페이지 › 내 계정에서 복사합니다. <a href="%s/login.html?join">가입하고 키 받기</a>' % api.SITE)
        hint.setOpenExternalLinks(True)
        hint.setWordWrap(True)
        f.addRow('', hint)
        self.who = QLabel('—')
        self.who.setWordWrap(True)
        f.addRow('계정', self.who)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(8)
        self.used = QLabel('')
        f.addRow('사용량', self.used)
        f.addRow('', self.bar)
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(QgsCoordinateReferenceSystem(api.setting('crs', 'EPSG:4326')))
        f.addRow('기본 좌표계', self.crs)
        self.radius = QSpinBox()
        self.radius.setRange(1, 5000)
        self.radius.setSuffix(' m')
        self.radius.setValue(int(api.setting('radius', 300)))
        f.addRow('주소 찾을 거리', self.radius)
        why = QLabel('찍은 자리(또는 표의 좌표)가 건물 위가 아니면, 이 거리 안에서 가장 가까운 건물 주소를 붙입니다. 이 거리 안에 건물이 없으면 찾은방식이 「실패」 입니다.')
        why.setWordWrap(True)
        why.setStyleSheet('color: gray')
        f.addRow('', why)
        links = QLabel(f'<a href="{api.SITE}/">내 계정 열기</a> · <a href="{api.SITE}/help.html#qgis">도움말</a> · <a href="mailto:reducelab@naver.com">문의</a>')
        links.setOpenExternalLinks(True)
        f.addRow('', links)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        test = QPushButton('연결 확인')
        box.addButton(test, QDialogButtonBox.ActionRole)
        test.clicked.connect(self.check)
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        v = QVBoxLayout(self)
        v.addLayout(f)
        v.addWidget(box)
        self.check()

    def check(self):
        old = api.setting('key')
        api.set_setting('key', self.key.text().strip())   # 지금 넣은 키로 물어봄
        try:
            r = api.call('/api/license')
        except api.ApiError as e:
            self.who.setText(f'연결하지 못했습니다: {e}')
            return
        finally:
            api.set_setting('key', old)
        used, lim = int(r.get('used') or 0), int(r.get('limit') or 0)
        if r.get('key') and r.get('plan') != 'free':
            self.who.setText(f"{r.get('name') or ''} · <b>{str(r.get('plan') or '').upper()}</b>")
            self.used.setText(f'오늘 {used:,} / {lim:,}건 · <b>남은 {max(0, lim - used):,}건</b> (홈페이지 · 엑셀 · QGIS 합계)')
        else:
            self.who.setText(('무료 회원 키 · ' if r.get('key') else '키 없음 · ') + '체험 중')
            self.used.setText(f'체험 {used:,} / {lim:,}건 · <b>남은 {max(0, lim - used):,}건</b> (이 PC · 이 인터넷 주소 기준 한 번)')
        self.bar.setMaximum(max(lim, 1))
        self.bar.setValue(min(used, lim))

    def save(self):
        api.set_setting('key', self.key.text().strip())
        api.set_setting('crs', self.crs.crs().authid() or 'EPSG:4326')
        api.set_setting('radius', self.radius.value())
        self.accept()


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
        self.action = QAction(QIcon(ICON), '설정 · 사용량…', self.iface.mainWindow())
        self.action.setToolTip('좌표랩: API 키 · 남은 건수')
        self.action.triggered.connect(lambda: Settings(self.iface.mainWindow()).exec_())
        self.iface.addPluginToMenu('좌표랩', self.action)
        # 전용 도구 모음 「좌표랩」: 아이콘 옆에 이름을 붙여 두 버튼이 무엇인지 바로 보이게
        self.bar = self.iface.addToolBar('좌표랩')
        self.bar.setObjectName('CoordLabToolbar')
        self.bar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.bar.addAction(self.action)
        self.pick = QAction(QIcon(PIN), '지도에서 주소 보기', self.iface.mainWindow())
        self.pick.setCheckable(True)
        self.pick.setToolTip('좌표랩: 지도를 누를 때마다 그 자리 주소를 「좌표랩 찍은 곳」 레이어에 쌓음 (1건씩 사용량)')
        self.panel = Panel(self.iface)
        self.iface.addTabifiedDockWidget(Qt.RightDockWidgetArea, self.panel, ['ProcessingToolbox'], True)
        self.panel.hide()   # 처음 찍을 때 나타남
        self.tool = Pick(self.iface, self.pick, self.panel)
        self.pick.triggered.connect(lambda on: self.iface.mapCanvas().setMapTool(self.tool) if on else self.iface.mapCanvas().unsetMapTool(self.tool))
        self.iface.addPluginToMenu('좌표랩', self.pick)
        self.bar.addAction(self.pick)
        self.help = QAction('도움말', self.iface.mainWindow())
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
