"""패널 [지오코딩] 화면: 엑셀 · CSV 끌어 놓기 → 주소 → 좌표 · 점 레이어 → 주소 (툴박스 1 · 2번을 뒤에서 돌림 · 끝나면 레이어 자동 추가)"""
import codecs
import os
import re

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsDataProvider, QgsMapLayerProxyModel, QgsProcessingAlgRunnerTask,
                       QgsProcessingContext, QgsProcessingFeedback, QgsProcessingOutputLayerDefinition, QgsProject, QgsVectorLayer)
from qgis.gui import QgsMapLayerComboBox, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt, QVariant
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
                                 QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import api

EXT = ('.xlsx', '.xls', '.csv')


def addr_field(lyr):
    """주소 열 고르기: 이름(주소 · 소재지 …) → 없으면 값이 주소처럼 생긴 열"""
    names = [f.name() for f in lyr.fields() if f.type() == QVariant.String] or lyr.fields().names()
    for kw in ('주소', '소재지', 'address', 'addr', '지번', '위치'):
        hit = next((n for n in names if kw in n.lower()), None)
        if hit:
            return hit
    rows = [f for _, f in zip(range(30), lyr.getFeatures())]
    pat = re.compile(r'(시|군|구|동|읍|면|리|로|길)\s*\d')
    return max(names, key=lambda n: sum(bool(pat.search(str(f[n] or ''))) for f in rows), default='')


def dropped(e):
    """끌어 온 것 중 첫 엑셀 · CSV 경로 (없으면 '')"""
    for u in e.mimeData().urls() if e.mimeData().hasUrls() else []:
        p = u.toLocalFile()
        if os.path.splitext(p)[1].lower() in EXT:
            return p
    return ''


class DropZone(QFrame):
    def __init__(self, take):
        super().__init__()
        self.setObjectName('drop')
        self.setAcceptDrops(True)
        self.take = take

    def lit(self, on):
        self.setProperty('on', on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if dropped(e):
            e.acceptProposedAction()
            self.lit(True)

    def dragLeaveEvent(self, e):
        self.lit(False)

    def dropEvent(self, e):
        self.lit(False)
        p = dropped(e)
        if p:
            e.acceptProposedAction()
            self.take(p)


def label(t, name='hint'):
    x = QLabel(t)
    x.setObjectName(name)
    x.setWordWrap(True)
    return x


class GeoTab(QWidget):
    def __init__(self, iface):
        super().__init__()
        self.iface = iface
        self.path, self.src, self.busy = '', None, None
        self.after = lambda: None   # 끝나면 (패널이 사용량을 다시 물음)
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 6, 4, 4)
        v.addWidget(label('주소 → 좌표', 'lbl'))
        self.zone = DropZone(self.load)
        z = QVBoxLayout(self.zone)
        z.setContentsMargins(12, 16, 12, 14)
        t = label('<b style="font-size:13px;color:#1f2733">엑셀 · CSV 파일을 여기에 끌어 놓기</b><br>주소 열을 찾아 좌표를 붙인 점 레이어를 만들어요')
        t.setAlignment(Qt.AlignCenter)
        z.addWidget(t)
        h = QHBoxLayout()
        h.addStretch(1)
        b = QPushButton('파일 고르기')
        b.clicked.connect(self.pick)
        h.addWidget(b)
        b = QPushButton('지금 레이어로')
        b.setToolTip('레이어 패널에서 고른 표 · 레이어의 주소 열로')
        b.clicked.connect(self.use_active)
        h.addWidget(b)
        h.addStretch(1)
        z.addLayout(h)
        v.addWidget(self.zone)

        self.box = QFrame()   # 파일을 놓은 뒤: 파일 · 시트 · 주소 열 · 미리보기 · [좌표 변환]
        self.box.setObjectName('cardf')
        bv = QVBoxLayout(self.box)
        h = QHBoxLayout()
        self.fname = QLabel()
        self.fname.setWordWrap(True)
        h.addWidget(self.fname, 1)
        b = QPushButton('다른 파일')
        b.clicked.connect(self.reset)
        h.addWidget(b)
        bv.addLayout(h)
        f = QFormLayout()
        self.sheet = QComboBox()
        self.sheet.activated.connect(lambda *_: self.open_sheet())
        self.sheet_lab = QLabel('시트')
        f.addRow(self.sheet_lab, self.sheet)
        self.col = QComboBox()
        self.col.activated.connect(lambda *_: self.preview())
        f.addRow('주소 열', self.col)
        bv.addLayout(f)
        self.pv = QTableWidget(0, 0)
        self.pv.verticalHeader().hide()
        self.pv.verticalHeader().setDefaultSectionSize(20)
        self.pv.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pv.setSelectionMode(QAbstractItemView.NoSelection)
        self.pv.setWordWrap(False)
        self.pv.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.pv.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bv.addWidget(self.pv)
        self.go = QPushButton()
        self.go.setObjectName('primary')
        self.go.clicked.connect(self.geocode)
        bv.addWidget(self.go)
        self.box.hide()
        v.addWidget(self.box)
        v.addWidget(label('지도 위에 끌어 놓아도 이 화면이 열려요. 성공한 건만 사용량에서 빠져요.'))

        v.addWidget(label('좌표 → 주소', 'lbl'))
        h = QHBoxLayout()
        self.pts = QgsMapLayerComboBox()
        self.pts.setFilters(QgsMapLayerProxyModel.PointLayer)
        h.addWidget(self.pts, 1)
        self.rev = QPushButton('주소 붙이기')
        self.rev.clicked.connect(self.reverse)
        h.addWidget(self.rev)
        v.addLayout(h)
        v.addWidget(label('점마다 도로명 · 지번 · 건물명을 붙여요. 건물 위가 아니면 아래 검색 반경 안 가장 가까운 건물이에요.'))

        self.prog = QFrame()   # 변환 중: 단계 · [취소] · 막대
        self.prog.setObjectName('cardf')
        pv = QVBoxLayout(self.prog)
        h = QHBoxLayout()
        self.stage = QLabel()
        self.stage.setWordWrap(True)
        h.addWidget(self.stage, 1)
        b = QPushButton('취소')
        b.clicked.connect(lambda: self.busy and self.busy[0].cancel())
        h.addWidget(b)
        pv.addLayout(h)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(6)
        pv.addWidget(self.bar)
        pv.addWidget(label('끝나면 결과 레이어가 지도에 추가돼요. 남은 사용량보다 많으면 거기까지만 변환해요.'))
        self.prog.hide()
        v.addWidget(self.prog)

        v.addWidget(label('옵션', 'lbl'))
        f = QFormLayout()
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(QgsCoordinateReferenceSystem(api.setting('crs', 'EPSG:4326')))
        self.crs.crsChanged.connect(lambda c: api.set_setting('crs', c.authid() or 'EPSG:4326'))
        self.crs.setToolTip('주소 → 좌표 결과 레이어 좌표계')
        f.addRow('결과 좌표계', self.crs)
        self.radius = QSpinBox()
        self.radius.setRange(1, 5000)
        self.radius.setSuffix(' m')
        self.radius.setValue(int(api.setting('radius', 300)))
        self.radius.valueChanged.connect(lambda x: api.set_setting('radius', x))
        self.radius.setToolTip('좌표 → 주소 · 좌표 검색: 건물 위가 아니면 이 반경 안 가장 가까운 건물 (없으면 실패)')
        f.addRow('검색 반경', self.radius)
        v.addLayout(f)
        v.addStretch(1)

    def msg(self, t, level=Qgis.Warning):
        self.iface.messageBar().pushMessage('좌표랩', t, level, 6)

    def pick(self):
        p, _ = QFileDialog.getOpenFileName(self, '좌표랩 · 주소가 든 파일', '', '엑셀 · CSV (*.xlsx *.xls *.csv)')
        if p:
            self.load(p)

    def use_active(self):
        lyr = self.iface.activeLayer()
        if not isinstance(lyr, QgsVectorLayer):
            return self.msg('레이어 패널에서 주소가 든 표 · 레이어를 먼저 고르세요')
        self.path = ''
        self.show_src(lyr, lyr.name(), [])

    def reset(self):
        self.box.hide()
        self.zone.show()

    def load(self, path):
        """엑셀 · CSV 열기 (시트가 여럿이면 고르는 칸) · 레이어 패널에는 아직 안 넣음"""
        lyr = QgsVectorLayer(path, os.path.splitext(os.path.basename(path))[0], 'ogr')
        if not lyr.isValid():
            return self.msg(f'파일 열기 실패 · {os.path.basename(path)}')
        self.path = path
        subs = [x.split(QgsDataProvider.sublayerSeparator())[1] for x in lyr.dataProvider().subLayers()]
        if len(subs) > 1:
            self.sheet.clear()
            self.sheet.addItems(subs)
            return self.open_sheet()
        self.show_src(self.encoded(lyr), os.path.basename(path), [])

    def open_sheet(self):
        s = self.sheet.currentText()
        name = os.path.splitext(os.path.basename(self.path))[0]
        lyr = QgsVectorLayer(f'{self.path}|layername={s}', f'{name} · {s}', 'ogr')
        self.show_src(lyr, os.path.basename(self.path), [self.sheet.itemText(i) for i in range(self.sheet.count())])

    def encoded(self, lyr):
        if self.path.lower().endswith('.csv'):   # 한글 CSV 는 CP949 가 많음
            try:
                with open(self.path, 'rb') as fh:
                    codecs.getincrementaldecoder('utf-8')().decode(fh.read(65536))
            except UnicodeDecodeError:
                lyr.setProviderEncoding('CP949')
        return lyr

    def show_src(self, lyr, title, sheets):
        self.src = lyr
        self.sheet.setVisible(len(sheets) > 1)
        self.sheet_lab.setVisible(len(sheets) > 1)
        self.fname.setText(f'<b>{title}</b> <span style="color:#6b7380">· {lyr.featureCount():,}줄</span>')
        names = [f.name() for f in lyr.fields() if f.type() == QVariant.String] or lyr.fields().names()
        self.col.clear()
        self.col.addItems(names)
        hit = addr_field(lyr)
        if hit in names:
            self.col.setCurrentText(hit)
        self.go.setText(f'좌표 변환 · {lyr.featureCount():,}건')
        self.zone.hide()
        self.box.show()
        self.preview()

    def preview(self):
        """앞 3줄 · 주소 열(맨 앞)은 파란 바탕 · 열은 최대 3개"""
        lyr, col = self.src, self.col.currentText()
        cols = ([col] if col else []) + [n for n in lyr.fields().names() if n != col][:2]
        self.pv.clear()
        self.pv.setColumnCount(len(cols))
        self.pv.setHorizontalHeaderLabels(cols)
        rows = [f for _, f in zip(range(3), lyr.getFeatures())]
        self.pv.setRowCount(len(rows))
        for r, f in enumerate(rows):
            for c, n in enumerate(cols):
                it = QTableWidgetItem(str(f[n] if f[n] is not None else ''))
                if n == col:
                    it.setBackground(QColor('#eef4ff'))
                    it.setForeground(QColor('#1d5fbf'))
                self.pv.setItem(r, c, it)
        hd = self.pv.horizontalHeader()
        hd.setSectionResizeMode(QHeaderView.Fixed)
        if cols:
            hd.setSectionResizeMode(0, QHeaderView.Stretch)   # 주소 열을 넓게
        for c in range(1, len(cols)):
            self.pv.setColumnWidth(c, 62)
        self.pv.setFixedHeight(hd.sizeHint().height() + 20 * len(rows) + 6)

    def geocode(self):
        if not self.src or not self.col.currentText():
            return self.msg('주소 열을 고르세요')
        self.run('coordlab:geocode', {'INPUT': self.src, 'FIELD': self.col.currentText(), 'BASIS': 0, 'CRS': self.crs.crs(), 'KEEP': True},
                 f'{self.src.name()} · 좌표', f'주소 → 좌표 · {self.src.featureCount():,}건')

    def reverse(self):
        lyr = self.pts.currentLayer()
        if lyr is None:
            return self.msg('점 레이어를 고르세요')
        self.run('coordlab:reverse', {'INPUT': lyr, 'RADIUS': self.radius.value()}, f'{lyr.name()} · 주소', f'좌표 → 주소 · {lyr.featureCount():,}건')

    def run(self, alg_id, params, out_name, title):
        """툴박스 도구를 QGIS 뒤에서 (화면이 멈추지 않게) · 결과는 끝나면 레이어 패널 맨 위에"""
        if self.busy:
            return self.msg('변환 중 · 끝나거나 [취소]한 뒤에 다시', Qgis.Info)
        alg = QgsApplication.processingRegistry().createAlgorithmById(alg_id)
        out = QgsProcessingOutputLayerDefinition('TEMPORARY_OUTPUT', QgsProject.instance())
        out.destinationName = out_name
        params = dict(params, OUTPUT=out)
        ctx, fb = QgsProcessingContext(), QgsProcessingFeedback()
        ctx.setProject(QgsProject.instance())
        task = QgsProcessingAlgRunnerTask(alg, params, ctx, fb)
        task.executed.connect(lambda ok, res: self.done(ok, alg, ctx, fb, title))
        fb.progressChanged.connect(lambda p: self.bar.setValue(int(p)))
        self.busy = (task, ctx, fb, alg)   # 끝날 때까지 지워지지 않게
        self.stage.setText(f'<b>{title}</b> 변환 중')
        self.bar.setValue(0)
        self.prog.show()
        self.go.setEnabled(False)
        self.rev.setEnabled(False)
        QgsApplication.taskManager().addTask(task)

    def done(self, ok, alg, ctx, fb, title):
        self.busy = None
        self.prog.hide()
        self.go.setEnabled(True)
        self.rev.setEnabled(True)
        self.after()
        if not ok:
            log = fb.textLog().strip().splitlines() if hasattr(fb, 'textLog') else []
            return self.msg(f'{title} · ' + ('취소' if fb.isCanceled() else (log[-1] if log else '실패')))
        from processing.gui.Postprocessing import handleAlgorithmResults
        handleAlgorithmResults(alg, ctx, fb)   # 결과 레이어를 프로젝트에 넣고 매칭결과별 색을 입힘
        self.msg(f'{title} 끝 · 지도에 추가됨', Qgis.Success)
