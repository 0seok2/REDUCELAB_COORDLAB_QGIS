"""좌표랩 QGIS 플러그인: 프로세싱 도구 · 검색창(zl) · 설정"""
import html
import os
from datetime import datetime

from qgis.core import (NULL, Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsField, QgsGeometry, QgsLocatorFilter,
                       QgsLocatorResult, QgsMarkerSymbol, QgsPalLayerSettings, QgsPointXY, QgsProject, QgsRectangle, QgsSingleSymbolRenderer,
                       QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.gui import QgsMapToolEmitPoint, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt, QTimer, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import (QAction, QApplication, QComboBox, QDockWidget, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                                 QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget)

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
WAIT = '찾는 중…'


def short(addr):
    """시 · 도 · 시군구를 떼고 짧게: '경기도 성남시 분당구 판교역로 166' → '판교역로 166' (세종처럼 시군구가 없어도 됨)"""
    w = (addr or '').split()[1:]
    while len(w) > 2 and w[0][-1] in '시군구':
        w = w[1:]
    return ' '.join(w) or addr or ''


def val(f, n):
    v = f[n]
    return '' if v is None or v == NULL else v


class SettingsBox(QWidget):
    """설정 · 사용량: 바꾸는 즉시 저장 (확인 버튼 없음)"""

    def __init__(self):
        super().__init__()
        f = QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        self.key = QLineEdit(api.setting('key'))
        self.key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.key.setPlaceholderText('비워 두면 이 PC 체험 10,000건')
        self.key.editingFinished.connect(self.save_key)
        f.addRow('API 키', self.key)
        hint = QLabel(f'좌표랩 홈페이지 › 내 계정에서 복사 · <a href="{api.SITE}/login.html?join">가입하고 키 받기</a>')
        hint.setOpenExternalLinks(True)
        hint.setWordWrap(True)
        f.addRow('', hint)
        self.used = QLabel('—')
        self.used.setWordWrap(True)
        f.addRow('사용량', self.used)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(6)
        f.addRow('', self.bar)
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(QgsCoordinateReferenceSystem(api.setting('crs', 'EPSG:4326')))
        self.crs.crsChanged.connect(lambda c: api.set_setting('crs', c.authid() or 'EPSG:4326'))
        f.addRow('기본 좌표계', self.crs)
        self.radius = QSpinBox()
        self.radius.setRange(1, 5000)
        self.radius.setSuffix(' m')
        self.radius.setValue(int(api.setting('radius', 300)))
        self.radius.valueChanged.connect(lambda v: api.set_setting('radius', v))
        self.radius.setToolTip('찍은 자리(또는 표의 좌표)가 건물 위가 아니면 이 거리 안에서 가장 가까운 건물 주소를 붙입니다. 없으면 찾은방식이 「실패」')
        f.addRow('주소 찾을 거리', self.radius)
        links = QLabel(f'<a href="{api.SITE}/">내 계정</a> · <a href="{api.SITE}/help.html#qgis">도움말</a> · <a href="mailto:reducelab@naver.com">문의</a>')
        links.setOpenExternalLinks(True)
        f.addRow('', links)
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
        self.used.setText('확인 중…')
        api.call_async('/api/license', None, self.show_usage)

    def show_usage(self, r, err):
        if err:
            return self.used.setText(f'연결하지 못했습니다: {err}')
        used, lim = int(r.get('used') or 0), int(r.get('limit') or 0)
        left = f'<b>남은 {max(0, lim - used):,}건</b>'
        if r.get('key') and r.get('plan') not in (None, 'free'):
            self.used.setText(f"{html.escape(r.get('name') or '')} · {str(r.get('plan')).upper()} · 오늘 {used:,} / {lim:,}건 · {left}")
        else:
            self.used.setText(f"{'무료 회원 키' if r.get('key') else '키 없음'} · 체험 {used:,} / {lim:,}건 · {left}")
        self.bar.setMaximum(max(lim, 1))
        self.bar.setValue(min(used, lim))


class Panel(QDockWidget):
    """「좌표랩」 패널: 지도에서 주소 보기 · 설정 · 사용량 · 찍은 곳 기록 (기록 = 「좌표랩 찍은 곳」 점 레이어)"""

    def __init__(self, iface, pick):
        super().__init__('좌표랩', iface.mainWindow())
        self.setObjectName('CoordLabPanel')
        self.iface = iface
        w = QWidget()
        v = QVBoxLayout(w)
        tb = QToolButton()
        tb.setDefaultAction(pick)   # 도구 모음 버튼과 같이 켜지고 꺼짐
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        tb.setMinimumHeight(30)
        v.addWidget(tb)
        self.fold = QToolButton()
        self.fold.setText('설정 · 사용량')
        self.fold.setCheckable(True)
        self.fold.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.fold.setStyleSheet('QToolButton{border:0;font-weight:bold}')
        v.addWidget(self.fold)
        self.settings = SettingsBox()
        v.addWidget(self.settings)
        self.fold.toggled.connect(self.folded)
        self.fold.setChecked(api.setting('fold', 'true') != 'false')
        self.folded(self.fold.isChecked())
        self.card = QLabel('[지도에서 주소 보기]를 켜고 지도를 누르면 그 자리 주소가 여기에 나오고, 「좌표랩 찍은 곳」 레이어에 점이 하나씩 쌓입니다.')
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
        h = QHBoxLayout()
        h.addWidget(QLabel('찍은 곳'))
        self.sort = QComboBox()
        self.sort.addItems(['최신순', '번호순'])
        self.sort.setCurrentIndex(int(api.setting('sort', 0)))
        self.sort.currentIndexChanged.connect(lambda i: (api.set_setting('sort', i), self.refresh()))
        h.addStretch(1)
        h.addWidget(self.sort)
        v.addLayout(h)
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

    def folded(self, on):
        self.fold.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.settings.setVisible(on)
        api.set_setting('fold', 'true' if on else 'false')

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

    def add_wait(self, lon, lat):
        """누르자마자 점부터 찍고(「찾는 중…」) 번호를 돌려줌 → 주소는 응답이 오면 fill"""
        lyr = self.layer(True)
        f = QgsFeature(lyr.fields())
        n = max([x['번호'] or 0 for x in lyr.getFeatures()] or [0]) + 1
        f.setAttributes([n, '', '', '', '', WAIT, None, round(lon, 7), round(lat, 7), datetime.now().strftime('%Y-%m-%d %H:%M:%S')])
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
            vals = {idx('찾은방식'): '오류', idx('도로명주소'): err}
        elif not g or g.get('level') == '실패':
            vals = {idx('찾은방식'): '실패'}
        else:
            vals = {idx('도로명주소'): g.get('road_addr') or '', idx('지번'): g.get('jibun_addr') or '', idx('건물명'): g.get('bld_nm') or '',
                    idx('우편번호'): g.get('zip') or '', idx('찾은방식'): g.get('level') or '', idx('거리_m'): round(g.get('distance_m') or 0, 1)}
        lyr.dataProvider().changeAttributeValues({fid: vals})
        lyr.triggerRepaint()
        it = self.list.currentItem()
        self.refresh(it.data(Qt.UserRole) if it else fid)

    def refresh(self, fid=None):
        lyr = self.layer()
        feats = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0, reverse=self.sort.currentIndex() == 0) if lyr else []
        if fid is None and self.list.currentItem():
            fid = self.list.currentItem().data(Qt.UserRole)
        self.list.blockSignals(True)
        self.list.clear()
        for f in feats:
            name = short(val(f, '도로명주소') or val(f, '지번')) if val(f, '찾은방식') not in (WAIT, '오류', '실패') \
                else f"{val(f, '찾은방식')}  ({f['위도']:.5f}, {f['경도']:.5f})"
            it = QListWidgetItem(f"{f['번호']}   {name}" + (f"\n      {f['건물명']}" if val(f, '건물명') else ''))
            it.setData(Qt.UserRole, f.id())
            self.list.addItem(it)
            if f.id() == fid:
                self.list.setCurrentItem(it)
        if not self.list.currentItem() and self.list.count():
            self.list.setCurrentRow(0)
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
        how = val(f, '찾은방식')
        kv = [('지번', short(val(f, '지번'))), ('건물명', val(f, '건물명')), ('우편번호', val(f, '우편번호')),
              ('찾은방식', f"{how} ({f['거리_m']:,.0f}m)" if val(f, '거리_m') else how), ('좌표', f"{f['위도']:.6f}, {f['경도']:.6f}")]
        title = short(val(f, '도로명주소') or val(f, '지번')) or how
        self.card.setText(f"<b style='font-size:13px'>{f['번호']} · {html.escape(title)}</b><table style='margin-top:4px'>"
                          + ''.join(f"<tr><td style='color:#777;padding-right:8px'>{k}</td><td>{html.escape(str(v))}</td></tr>" for k, v in kv) + '</table>')

    def act(self, name):
        f, lyr = self.cur(), self.layer()
        if name == '전체 복사':
            rows = sorted(lyr.getFeatures(), key=lambda x: x['번호'] or 0) if lyr else []
            txt = '\n'.join(['\t'.join(n for n, _ in FIELDS)] + ['\t'.join(str(val(x, n)) for n, _ in FIELDS) for x in rows])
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
            QApplication.clipboard().setText({'도로명 복사': val(f, '도로명주소') or val(f, '지번'), '지번': val(f, '지번'), '좌표': f'{lat:.6f}, {lon:.6f}'}[name])
            self.iface.messageBar().pushMessage('좌표랩', '복사했습니다', Qgis.Success, 2)
        elif name == '로드뷰':
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/roadview/{lat},{lon}'))
        elif name == '카카오맵':
            nm = QUrl.toPercentEncoding((val(f, '건물명') or short(val(f, '도로명주소')) or '좌표랩').replace(',', ' ')).data().decode()
            QDesktopServices.openUrl(QUrl(f'https://map.kakao.com/link/map/{nm},{lat},{lon}'))
        elif name == '이 점 지우기':
            lyr.dataProvider().deleteFeatures([f.id()])
            lyr.triggerRepaint()
            self.list.setCurrentItem(None)
            self.refresh()


class Pick(QgsMapToolEmitPoint):
    """[지도에서 주소 보기]: 누르자마자 점을 찍고, 주소는 화면을 멈추지 않고 받아 와서 채움 (연달아 눌러도 밀리지 않음)"""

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
        fid = self.panel.add_wait(p.x(), p.y())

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
        self.pick = QAction(QIcon(PIN), '지도에서 주소 보기', win)
        self.pick.setCheckable(True)
        self.pick.setToolTip('좌표랩: 지도를 누를 때마다 그 자리 주소를 「좌표랩 찍은 곳」 레이어에 쌓음 (1건씩 사용량)')
        self.tool = Pick(self.iface, self.pick)
        self.panel = Panel(self.iface, self.pick)
        self.tool.panel = self.panel
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.panel)   # 툴박스와 따로 떨어진 독립 패널
        self.panel.hide()
        self.pick.triggered.connect(lambda on: self.iface.mapCanvas().setMapTool(self.tool) if on else self.iface.mapCanvas().unsetMapTool(self.tool))
        self.pick.toggled.connect(lambda on: on and (self.panel.show(), self.panel.raise_()))
        self.action = self.panel.toggleViewAction()   # 「좌표랩 패널」: 설정 · 사용량 · 찍은 곳이 한 패널에
        self.action.setIcon(QIcon(ICON))
        self.action.setText('좌표랩 패널')
        self.action.setToolTip('좌표랩: 지도에서 주소 보기 · 설정 · 사용량 · 찍은 곳')
        self.iface.addPluginToMenu('좌표랩', self.action)
        self.iface.addPluginToMenu('좌표랩', self.pick)
        self.bar = self.iface.addToolBar('좌표랩')
        self.bar.setObjectName('CoordLabToolbar')
        self.bar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.bar.addAction(self.action)
        self.bar.addAction(self.pick)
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
