"""좌표랩 QGIS 플러그인: 프로세싱 도구 · 검색창(zl) · 설정"""
import os

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsLocatorFilter, QgsLocatorResult, QgsPointXY, QgsProject, QgsRectangle
from qgis.gui import QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import QAction, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QSpinBox, QVBoxLayout

from . import api
from .algs import Provider

ICON = os.path.join(os.path.dirname(__file__), 'icon.png')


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
        self.crs.setCrs(QgsCoordinateReferenceSystem(api.setting('crs', 'EPSG:5179')))
        f.addRow('기본 좌표계', self.crs)
        self.radius = QSpinBox()
        self.radius.setRange(1, 5000)
        self.radius.setSuffix(' m')
        self.radius.setValue(int(api.setting('radius', 300)))
        f.addRow('좌표 → 주소 거리', self.radius)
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
        api.set_setting('crs', self.crs.crs().authid() or 'EPSG:5179')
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
        self.iface.addToolBarIcon(self.action)   # 도구 모음 아이콘 한 번에 키 · 남은 건수
        self.help = QAction('도움말', self.iface.mainWindow())
        self.help.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(api.SITE + '/help.html#qgis')))
        self.iface.addPluginToMenu('좌표랩', self.help)

    def unload(self):
        QgsApplication.processingRegistry().removeProvider(self.provider)
        self.iface.deregisterLocatorFilter(self.search)
        self.iface.removePluginMenu('좌표랩', self.action)
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginMenu('좌표랩', self.help)
