"""프로세싱 툴박스 「좌표랩」: 주소 → 좌표 · 좌표 → 주소 · 반경 건물 · 필지 · 위치도 일괄 출력 · 토지 정보 · 행정구역 경계"""
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from qgis.core import (QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFeatureRequest, QgsFeatureSink,
                       QgsField, QgsFields, QgsFillSymbol, QgsGeometry, QgsMarkerSymbol, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm,
                       QgsProcessingException, QgsProcessingLayerPostProcessorInterface, QgsProcessingParameterBoolean,
                       QgsProcessingParameterCrs, QgsProcessingParameterEnum, QgsProcessingParameterFeatureSink,
                       QgsProcessingParameterFeatureSource, QgsProcessingParameterField, QgsProcessingParameterNumber,
                       QgsProcessingParameterExtent, QgsProcessingParameterPoint, QgsProcessingProvider, QgsRendererCategory, QgsWkbTypes,
                       QgsLineSymbol, QgsMapRendererParallelJob, QgsMapSettings, QgsProcessingParameterDefinition,
                       QgsProcessingParameterFolderDestination, QgsProcessingParameterScale, QgsProcessingParameterString, QgsProject, QgsRectangle, QgsSingleSymbolRenderer,
                       QgsVectorLayer)
from qgis.PyQt.QtCore import QEventLoop, QPointF, QRectF, QSize, QStandardPaths, Qt, QUrl, QVariant
from qgis.PyQt.QtGui import QColor, QDesktopServices, QFont, QIcon, QImage, QPainter, QPen, QPolygonF

from . import api, bounds

WGS84 = QgsCoordinateReferenceSystem('EPSG:4326')
UTMK = QgsCoordinateReferenceSystem('EPSG:5179')   # 건물 · 필지 모양은 서버에서 이 좌표계로 옴
GEO = [('level', '매칭결과'), ('note', '변환사유'), ('road_addr', '도로명주소'), ('jibun_addr', '지번주소'), ('bld_nm', '건물명'), ('zip', '우편번호'),
       ('sido', '시도'), ('sigungu', '시군구'), ('hjd_nm', '행정동'), ('bjd_cd', '법정동코드'), ('mgt_no', '건물관리번호')]
REV = [('road_addr', '도로명주소_좌표'), ('jibun_addr', '지번주소_좌표'), ('bld_nm', '건물명_좌표'), ('zip', '우편번호_좌표'), ('level', '찾은방식'), ('distance_m', '거리m')]
ICON = QIcon(os.path.join(os.path.dirname(__file__), 'icon.png'))


class Style(QgsProcessingLayerPostProcessorInterface):
    """결과 레이어를 매칭결과별 색으로"""
    keep = []

    PAL = ['#2f6bff', '#16a34a', '#d97706', '#7c3aed', '#0891b2', '#dc2626', '#65a30d', '#db2777', '#a16207', '#475569', '#0d9488', '#9333ea']

    def __init__(self, field):
        super().__init__()
        self.field = field

    def postProcessLayer(self, layer, context, feedback):
        if self.field is None:   # 행정구역 경계: 보라 점선 · 이름 라벨
            return bounds.style(layer)
        cats = []
        seen = set(layer.uniqueValues(layer.fields().indexOf(self.field)))
        if layer.geometryType() == QgsWkbTypes.PolygonGeometry:   # 건물 용도 · 지목: 많은 순서대로 색
            idx = layer.fields().indexOf(self.field)
            cnt = {}
            for f in layer.getFeatures():
                cnt[f[idx]] = cnt.get(f[idx], 0) + 1
            for i, v in enumerate(sorted(cnt, key=lambda v: -cnt[v])):
                c = self.PAL[i] if i < len(self.PAL) else '#94a3b8'
                cats.append(QgsRendererCategory(v, QgsFillSymbol.createSimple({'color': ','.join(str(int(c[j:j + 2], 16)) for j in (1, 3, 5)) + ',150', 'outline_color': c, 'outline_width': '0.3'}), f'{v} ({cnt[v]:,})'))
            layer.setRenderer(QgsCategorizedSymbolRenderer(self.field, cats))
            layer.triggerRepaint()
            return
        for name, color in api.LEVELS + [(v, '#e11d48') for v in sorted(map(str, seen)) if v not in dict(api.LEVELS)]:
            if name in seen:
                sym = QgsMarkerSymbol.createSimple({'name': 'circle', 'color': color, 'outline_color': '#ffffff', 'size': '2.4'})
                cats.append(QgsRendererCategory(name, sym, name))
        if cats:
            layer.setRenderer(QgsCategorizedSymbolRenderer(self.field, cats))
            layer.triggerRepaint()

    @classmethod
    def attach(cls, context, dest, field):
        if context.willLoadLayerOnCompletion(dest):
            s = cls(field)
            cls.keep.append(s)   # 파이썬 객체가 사라지지 않게
            context.layerToLoadOnCompletionDetails(dest).setPostProcessor(s)


def number(v):
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def quota_note(feedback, rows):
    """실행 전: 사용량 · 남은 건수. 남은 건수보다 행이 많으면 미리 알림"""
    text, left = api.quota()
    feedback.pushInfo('사용량 · ' + text)
    if left is not None and rows > left:
        feedback.reportError(f'경고 · 잔여 {left:,} < 행 {rows:,} (중간 중단 가능 · 성공 건만 차감)', False)


def need_pro(what, feedback=None):
    """PRO 전용 기능: 키 · 요금제 확인 (아니면 멈춤)"""
    if not api.setting('key').strip():
        raise QgsProcessingException(f'{what} · PRO 전용 · 좌표랩 패널 › 설정 탭에 PRO 계정 키 입력 ({api.SITE}/login.html)')
    try:
        r = api.call('/api/license', feedback=feedback)
    except api.ApiError as e:
        raise QgsProcessingException(f'키 확인 실패 · {e}')
    if r.get('plan') != 'pro':
        raise QgsProcessingException(f"{what} · PRO 전용 · 지금 {api.plan_text(r).split(' · ')[0]} · 내 계정에서 PRO 신청 ({api.SITE}/login.html)")


class Base(QgsProcessingAlgorithm):
    def group(self):
        return ''

    def groupId(self):
        return ''

    def icon(self):
        return ICON

    def createInstance(self):
        return type(self)()

    @staticmethod
    def batches(items):
        for a in range(0, len(items), api.BATCH):
            yield a, items[a:a + api.BATCH]


class Geocode(Base):
    BASIS = ['건물 중심', '건물 출입구']

    def name(self):
        return 'geocode'

    def displayName(self):
        return '1. 주소 → 좌표 (지오코딩)'   # 툴박스는 가나다순 → 번호로 순서 고정

    def shortHelpString(self):
        return ('입력: 레이어 · CSV · 엑셀 + 주소 필드\n'
                '출력: 점 레이어 + 매칭결과 · 도로명 · 지번 · 건물명 · 우편번호 · X · Y\n'
                '매칭: 정확 · 근사번지 · 건물명 · 도로중심 · 유사도로명 · 읍면동중심 …\n'
                '자료: 행정안전부 도로명주소 (건물 단위)\n'
                '사용량: 성공 건만 차감 · 키 없으면 체험 10,000건 (좌표랩 패널 › 설정)')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '입력 레이어', [QgsProcessing.TypeVector]))
        self.addParameter(QgsProcessingParameterField('FIELD', '주소 필드', parentLayerParameterName='INPUT', type=QgsProcessingParameterField.String))
        self.addParameter(QgsProcessingParameterEnum('BASIS', '좌표 위치', self.BASIS, defaultValue=0))
        self.addParameter(QgsProcessingParameterCrs('CRS', '출력 좌표계', defaultValue=api.setting('crs', 'EPSG:4326')))
        self.addParameter(QgsProcessingParameterBoolean('KEEP', '실패 행 포함', defaultValue=True))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPoint))

    def processAlgorithm(self, params, context, feedback):
        context.setInvalidGeometryCheck(QgsFeatureRequest.GeometryNoCheck)   # 모양이 깨진 행도 그대로 받음 (주소 · 점만 씀)
        src = self.parameterAsSource(params, 'INPUT', context)
        field = self.parameterAsString(params, 'FIELD', context)
        center = self.parameterAsEnum(params, 'BASIS', context) == 0
        crs = self.parameterAsCrs(params, 'CRS', context)
        keep = self.parameterAsBool(params, 'KEEP', context)
        fields = QgsFields(src.fields())
        names = set(fields.names())
        out_names = []
        for _, label in GEO + [('', 'X'), ('', 'Y')]:   # 같은 이름 열이 있으면 _1 을 붙임 · X · Y 는 출력 좌표계 값
            n, i = label, 1
            while n in names:
                n, i = f'{label}_{i}', i + 1
            names.add(n)
            out_names.append(n)
            fields.append(QgsField(n, QVariant.Double if label in ('X', 'Y') else QVariant.String))
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, QgsWkbTypes.Point, crs)
        tr = QgsCoordinateTransform(WGS84, crs, context.transformContext())
        feats = list(src.getFeatures())
        total, found = len(feats) or 1, 0
        quota_note(feedback, len(feats))
        for a, part in self.batches(feats):
            if feedback.isCanceled():
                break
            q = [str(f[field] or '').strip()[:300] for f in part]
            try:
                res = api.call('/api/geocode', {'q': q}, feedback)['results']
            except api.ApiError as e:
                if a == 0:
                    raise QgsProcessingException(str(e))
                feedback.reportError(f'중단 · {a:,}행 · {e} (이전 결과 저장)', True)
                break
            for f, g, text in zip(part, res, q):
                g = g or {}
                lon, lat = (g.get('clon'), g.get('clat')) if center and g.get('clon') is not None else (g.get('lon'), g.get('lat'))
                if lon is None and not keep:
                    continue
                o = QgsFeature(fields)
                pt = tr.transform(QgsPointXY(lon, lat)) if lon is not None else None
                o.setAttributes(f.attributes() + [None if not text else str(g.get(k) if g.get(k) is not None else '') for k, _ in GEO]
                                + ([round(pt.x(), 7 if crs.isGeographic() else 2), round(pt.y(), 7 if crs.isGeographic() else 2)] if pt else [None, None]))
                if pt:
                    found += 1
                    o.setGeometry(QgsGeometry.fromPointXY(pt))
                sink.addFeature(o, QgsFeatureSink.FastInsert)
            d = min(a + api.BATCH, len(feats))
            feedback.setProgress(d / total * 100)
            feedback.pushInfo(f'{d:,} / {len(feats):,}행 · 성공 {found / d * 100:.1f}%')
        feedback.pushInfo('사용량 · ' + api.quota()[0])
        Style.attach(context, dest, out_names[0])
        return {'OUTPUT': dest, 'FOUND': found}


class Reverse(Base):
    def name(self):
        return 'reverse'

    def displayName(self):
        return '2. 좌표 → 주소 (역지오코딩)'

    def shortHelpString(self):
        return ('입력: 점 레이어, 또는 표 + X · Y 필드 · 좌표계\n'
                '출력: 도로명 · 지번 · 건물명 · 우편번호 · 찾은방식 · 거리m\n'
                '순서: 건물 → 필지 지번 → 검색 반경 안 가장 가까운 건물\n'
                '찾은방식: 건물 · 필지 · 지번 · 인접 · 실패\n'
                '한 곳만: 좌표랩 패널 › [주소 식별]')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '입력 레이어', [QgsProcessing.TypeVector]))
        self.addParameter(QgsProcessingParameterField('XF', 'X 필드 (표)', parentLayerParameterName='INPUT', optional=True))
        self.addParameter(QgsProcessingParameterField('YF', 'Y 필드 (표)', parentLayerParameterName='INPUT', optional=True))
        self.addParameter(QgsProcessingParameterCrs('INCRS', 'X · Y 좌표계 (표)', defaultValue='EPSG:4326'))
        self.addParameter(QgsProcessingParameterNumber('RADIUS', '검색 반경 (m)', QgsProcessingParameterNumber.Integer,
                                                       int(api.setting('radius', 300)), minValue=1, maxValue=5000))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPoint))

    def processAlgorithm(self, params, context, feedback):
        context.setInvalidGeometryCheck(QgsFeatureRequest.GeometryNoCheck)   # 모양이 깨진 행도 그대로 받음 (주소 · 점만 씀)
        src = self.parameterAsSource(params, 'INPUT', context)
        radius = self.parameterAsInt(params, 'RADIUS', context)
        fields = QgsFields(src.fields())
        out_names = []
        for _, label in REV:
            n = label if fields.indexOf(label) < 0 else label + '_1'
            out_names.append(n)
            fields.append(QgsField(n, QVariant.Double if label == '거리m' else QVariant.String))
        xf, yf = self.parameterAsString(params, 'XF', context), self.parameterAsString(params, 'YF', context)
        xy = bool(xf and yf)   # 표: X · Y 열로 점을 만듦
        if not xy and src.wkbType() in (QgsWkbTypes.NoGeometry, QgsWkbTypes.Unknown):
            raise QgsProcessingException('도형 없음 · X · Y 필드와 좌표계 지정 필요')
        crs = self.parameterAsCrs(params, 'INCRS', context) if xy else src.sourceCrs()
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, QgsWkbTypes.Point if xy else src.wkbType(), crs)
        tr = QgsCoordinateTransform(crs, WGS84, context.transformContext())
        feats = list(src.getFeatures())
        geoms = {}
        for f in feats:
            if xy:
                x, y = number(str(f[xf]).replace(',', '')), number(str(f[yf]).replace(',', ''))
                geoms[f.id()] = QgsGeometry.fromPointXY(QgsPointXY(x, y)) if x is not None and y is not None else QgsGeometry()
            else:
                geoms[f.id()] = f.geometry()
        total = len(feats) or 1
        quota_note(feedback, len(feats))
        for a, part in self.batches(feats):
            if feedback.isCanceled():
                break
            pts = []
            for f in part:
                g = geoms[f.id()]
                try:
                    p = tr.transform(g.centroid().asPoint()) if g and not g.isEmpty() else None
                except Exception:   # 좌표계를 잘못 고른 값 등
                    p = None
                pts.append([round(p.x(), 7), round(p.y(), 7)] if p else [0, 0])
            try:
                res = api.call('/api/nearby', {'points': pts, 'radius': radius}, feedback)['results']
            except api.ApiError as e:
                if a == 0:
                    raise QgsProcessingException(str(e))
                feedback.reportError(f'중단 · {a:,}행 · {e} (이전 결과 저장)', True)
                break
            for f, g in zip(part, res):
                g = g or {'level': '실패'}
                o = QgsFeature(fields)
                o.setGeometry(geoms[f.id()])
                o.setAttributes(f.attributes() + [g.get(k) if k == 'distance_m' else str(g.get(k) or '') for k, _ in REV])
                sink.addFeature(o, QgsFeatureSink.FastInsert)
            feedback.setProgress(min(a + api.BATCH, len(feats)) / total * 100)
        feedback.pushInfo('사용량 · ' + api.quota()[0])
        Style.attach(context, dest, out_names[4])
        return {'OUTPUT': dest}


class Area(Base):
    KINDS = [('건축물', '/api/buildings', 'buildings'), ('지적도 (필지 · 지목)', '/api/parcels', 'parcels')]
    BLD = [('nm', '건물명', 0), ('dong', '동', 0), ('use', '용도', 0), ('etc', '기타용도', 0), ('struct', '구조', 0), ('road', '도로명주소', 0), ('jibun', '지번주소', 0),
           ('zip', '우편번호', 0), ('site', '대지면적', 1), ('area', '건축면적', 1), ('bcr', '건폐율', 1), ('gfa', '연면적', 1), ('far', '용적률', 1),
           ('h', '높이', 1), ('gro', '지상층', 1), ('und', '지하층', 1), ('hh', '세대수', 1), ('park', '주차', 1), ('appr', '사용승인일', 0), ('sn', '건물관리번호', 0)]
    PCL = [('jibun', '지번', 0), ('use', '지목', 0), ('site', '면적', 1), ('pnu', 'PNU', 0)]

    def name(self):
        return 'area'

    def displayName(self):
        return '3. 사업지 건물 · 필지 (반경 · 영역)'

    def shortHelpString(self):
        return ('범위: 셋 중 하나 (여러 개면 폴리곤 > 사각형 > 반경)\n'
                '  · 중심점 (… → 지도에서 선택) + 반경 (최대 3,000m)\n'
                '  · 사각형 영역 (▾ → 지도 캔버스에서 그리기) · PRO\n'
                '  · 폴리곤 레이어 (선택한 객체만 가능) · PRO\n'
                '출력: 범위에 걸친 건물 (건축물대장) 또는 필지 (지목 · 면적) 폴리곤\n'
                '한도: 범위 하나 최대 30 km² · 폴리곤이 떨어져 있으면 조각마다 분석 1회\n'
                '사용량: 분석 1회씩 · 하루 한도: 키 없음 2 · 무료 회원 10 · basic 50 · pro 200')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterEnum('KIND', '대상', [k[0] for k in self.KINDS], defaultValue=0))
        self.addParameter(QgsProcessingParameterPoint('CENTER', '중심점', optional=True))
        self.addParameter(QgsProcessingParameterNumber('RADIUS', '반경 (m)', QgsProcessingParameterNumber.Integer, 300, minValue=10, maxValue=3000))
        self.addParameter(QgsProcessingParameterExtent('EXTENT', '사각형 영역 (PRO)', optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource('POLY', '폴리곤 레이어 (PRO)', [QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPolygon))

    def processAlgorithm(self, params, context, feedback):
        label, path, key = self.KINDS[self.parameterAsEnum(params, 'KIND', context)]
        cols = self.BLD if key == 'buildings' else self.PCL
        areas = self.areas(params, context, feedback)
        items, seen, cut = [], set(), False
        for n, area in enumerate(areas):
            if feedback.isCanceled():
                break
            try:
                res = api.call(path, {'area': area}, feedback)
            except api.ApiError as e:
                if not items:
                    raise QgsProcessingException(str(e))
                feedback.reportError(f'중단 · {n + 1}번째 범위 · {e} (앞 범위 결과는 저장)')
                break
            cut = cut or bool(res.get('truncated'))
            for it in res.get(key) or []:   # 범위가 여러 개면 겹친 건물 · 필지는 한 번만
                k = it.get('sn') or it.get('pnu') or str(it.get('geom'))[:200]
                if k not in seen:
                    seen.add(k)
                    items.append(it)
            if len(areas) > 1:
                feedback.setProgress((n + 1) / len(areas) * 100)
        fields = QgsFields()
        for _, n, num in cols:
            fields.append(QgsField(n, QVariant.Double if num else QVariant.String))
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, QgsWkbTypes.MultiPolygon, UTMK)
        for it in items:
            rings = [[QgsPointXY(g[i], g[i + 1]) for i in range(0, len(g) - 1, 2)] for g in it.get('geom') or []]
            if not rings or len(rings[0]) < 3:
                continue
            o = QgsFeature(fields)
            g = QgsGeometry.fromPolygonXY(rings)
            if not g.isGeosValid():   # 꼬인 · 겹친 테두리는 고쳐서 넣음 (다른 도구에서 '잘못된 도형' 으로 멈추지 않게)
                g = g.makeValid().convertToType(QgsWkbTypes.PolygonGeometry, True) or QgsGeometry()
            if g.isEmpty():
                continue
            g.convertToMultiType()
            o.setGeometry(g)
            o.setAttributes([number(it.get(k)) if num else str(it.get(k) or '') for k, _, num in cols])
            sink.addFeature(o, QgsFeatureSink.FastInsert)
        feedback.pushInfo(f'{label} {len(items):,}개 · 범위 {len(areas)}개' + (' (상한 초과 · 일부만)' if cut else ''))
        Style.attach(context, dest, '용도' if key == 'buildings' else '지목')
        return {'OUTPUT': dest, 'COUNT': len(items)}

    def areas(self, params, context, feedback):
        """범위 → 서버에 보낼 테두리들 ([[x, y], …] EPSG:5179). 폴리곤 > 사각형 > 반경"""
        src = self.parameterAsSource(params, 'POLY', context)
        if src or params.get('EXTENT') not in (None, ''):
            need_pro('영역으로 가져오기 (사각형 · 폴리곤)', feedback)
            if src:
                tr = QgsCoordinateTransform(src.sourceCrs(), UTMK, context.transformContext())
                gs = []
                for f in src.getFeatures():
                    g = QgsGeometry(f.geometry())
                    if not g.isEmpty():
                        g.transform(tr)
                        gs.append(g.makeValid() if not g.isGeosValid() else g)
                if not gs:
                    raise QgsProcessingException('폴리곤 레이어에 도형 없음')
                g = QgsGeometry.unaryUnion(gs)   # 붙어 있는 폴리곤은 하나로
            else:
                g = QgsGeometry.fromRect(self.parameterAsExtent(params, 'EXTENT', context, UTMK))
            out = []
            for part in g.asGeometryCollection() if g.isMultipart() else [g]:
                if part.type() != QgsWkbTypes.PolygonGeometry or part.isEmpty():
                    continue
                tol = 0.5
                while sum(len(r) for r in part.asPolygon()) > 1500:   # 서버는 꼭짓점 2,000개까지 → 모양 유지하며 줄임
                    part, tol = part.simplify(tol), tol * 2
                ring = part.asPolygon()[0]
                if ring[0] == ring[-1]:
                    ring = ring[:-1]
                out.append([[round(p.x(), 1), round(p.y(), 1)] for p in ring])
            if len(out) > 20:
                raise QgsProcessingException(f'떨어진 조각 {len(out)}개 · 최대 20개 (조각마다 분석 1회) · 객체를 골라 나눠 실행')
            if len(out) > 1:
                feedback.pushInfo(f'떨어진 조각 {len(out)}개 → 분석 {len(out)}회')
            return out
        if params.get('CENTER') in (None, ''):
            raise QgsProcessingException('범위 없음 · 중심점 · 사각형 영역 · 폴리곤 레이어 중 하나')
        c = self.parameterAsPoint(params, 'CENTER', context, UTMK)   # 찍은 점을 EPSG:5179(m) 로
        r = self.parameterAsInt(params, 'RADIUS', context)
        return [[[round(c.x() + r * math.cos(a * math.pi / 32), 1), round(c.y() + r * math.sin(a * math.pi / 32), 1)] for a in range(64)]]


class Capture(Base):
    """아틀라스를 간단하게: 객체마다 확대 → 축척 맞춤 → PNG (+ .pgw) 저장. 레이어 · 스타일은 지금 지도 그대로"""
    STD = [100, 200, 250, 500, 1000, 1200, 2500, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000]
    PAPER = [('A4 가로', 297, 210), ('A4 세로', 210, 297), ('A3 가로', 420, 297), ('A3 세로', 297, 420)]
    NOW = '(현재 지도 화면)'
    AROUND = [('그대로', 0), ('흐리게', 140), ('비우기 (대상 밖 배경색)', 255)]   # 대상 밖 덮개 불투명도
    MARKS = [('TITLE', '① 제목 (기준 필드 값)', True), ('OUTLINE', '② 대상 테두리', True), ('NORTH', '③ 방위표', True),
             ('SCALEBAR', '④ 축척 막대 · 축척', True), ('FOOTER', '⑤ 좌표계 · 날짜', True),
             ('PGW', '좌표 파일 (.pgw · .prj) 함께 저장', True)]
    DL = os.path.join(QStandardPaths.writableLocation(QStandardPaths.DownloadLocation) or os.path.expanduser('~'), 'coordlab capture')

    def name(self):
        return 'capture'

    def displayName(self):
        return '4. 위치도 일괄 출력'

    def shortHelpString(self):
        return ('입력: 레이어 (선택한 객체만 가능)\n'
                '기준 필드: 값 순서(가나다 · 숫자)대로 출력 · 파일명 · 제목 (비우면 객체 순서 · 번호)\n'
                '동작: 객체마다 확대 → 축척 맞춤 → PNG\n'
                '출력: {기준값}.png + .pgw (폴더 기본: 다운로드\\coordlab capture)\n'
                '스타일: 지금 지도 그대로 (고급 › 지도 테마)\n'
                '축척: 비우면 자동 (표준 축척으로 올림) · 지정하면 고정\n'
                '고급: 대상 밖 흐리게 · 비우기 · 대상 객체만 · 용지 · dpi · 여백\n'
                '조건: API 키 필요 (무료 회원 가능) · 사용량 차감 없음')

    def flags(self):
        return super().flags() | QgsProcessingAlgorithm.FlagNoThreading   # 지도 레이어를 그리므로 화면 스레드에서

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '입력 레이어', [QgsProcessing.TypeVectorAnyGeometry]))
        self.addParameter(QgsProcessingParameterField('NAME', '기준 필드 (순서 · 파일명 · 제목)', parentLayerParameterName='INPUT', optional=True))
        self.addParameter(QgsProcessingParameterScale('SCALE', '축척 (비우면 자동)', optional=True))
        self.addParameter(QgsProcessingParameterFolderDestination('FOLDER', '저장 폴더', defaultValue=self.DL, optional=True))
        themes = [self.NOW] + QgsProject.instance().mapThemeCollection().mapThemes()
        adv = [QgsProcessingParameterEnum('THEME', '지도 테마', themes, defaultValue=self.NOW, usesStaticStrings=True),
               QgsProcessingParameterEnum('PAPER', '용지', [p[0] for p in self.PAPER], defaultValue=0),
               QgsProcessingParameterNumber('DPI', '해상도 (dpi)', QgsProcessingParameterNumber.Integer, 300, minValue=72, maxValue=600),
               QgsProcessingParameterNumber('MARGIN', '여백 (%)', QgsProcessingParameterNumber.Integer, 10, minValue=0, maxValue=200),
               QgsProcessingParameterEnum('AROUND', '대상 밖', [a[0] for a in self.AROUND], defaultValue=0),
               QgsProcessingParameterBoolean('ONLY', '대상 객체만 (같은 레이어 다른 객체 숨김)', defaultValue=False)]
        adv += [QgsProcessingParameterBoolean(k, label, defaultValue=d) for k, label, d in self.MARKS]
        for p in adv:
            p.setFlags(p.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
            self.addParameter(p)

    def processAlgorithm(self, params, context, feedback):
        if not api.setting('key').strip():
            raise QgsProcessingException(f'API 키 필요 · 좌표랩 패널 › 설정 탭에 키 입력 (무료 회원 가능 · {api.SITE}/login.html?join)')
        try:
            lic = api.call('/api/license', feedback=feedback)
        except api.ApiError as e:
            raise QgsProcessingException(f'키 확인 실패 · {e}')
        if not lic.get('key'):
            raise QgsProcessingException('API 키 확인 안 됨 · 좌표랩 패널 › 설정 탭에서 키 확인')
        src = self.parameterAsSource(params, 'INPUT', context)
        lyr = self.parameterAsVectorLayer(params, 'INPUT', context)
        fixed = self.parameterAsDouble(params, 'SCALE', context) if params.get('SCALE') not in (None, '') else 0
        raw = params.get('FOLDER')
        raw = raw.sink.staticValue() if hasattr(raw, 'sink') else raw
        folder = self.DL if raw in (None, '', 'TEMPORARY_OUTPUT') else self.parameterAsString(params, 'FOLDER', context)
        os.makedirs(folder, exist_ok=True)
        name_f = self.parameterAsString(params, 'NAME', context)
        theme = self.parameterAsEnumString(params, 'THEME', context)
        _, pw, ph = self.PAPER[self.parameterAsEnum(params, 'PAPER', context)]
        dpi = self.parameterAsInt(params, 'DPI', context)
        margin = self.parameterAsInt(params, 'MARGIN', context) / 100
        on = {k: self.parameterAsBool(params, k, context) for k, _, _ in self.MARKS}
        alpha = self.AROUND[self.parameterAsEnum(params, 'AROUND', context)][1]
        only = self.parameterAsBool(params, 'ONLY', context)
        prj = QgsProject.instance()
        crs = prj.crs()
        mtc = prj.mapThemeCollection()
        if theme and theme != self.NOW and mtc.hasMapTheme(theme):
            layers, styles = mtc.mapThemeVisibleLayers(theme), mtc.mapThemeStyleOverrides(theme)
        else:
            root = prj.layerTreeRoot()
            shown = set(root.checkedLayers())
            layers, styles = [x for x in root.layerOrder() if x in shown], {}   # 사용자 레이어 순서 그대로
        ms = QgsMapSettings()
        ms.setDestinationCrs(crs)
        ms.setTransformContext(prj.transformContext())
        ms.setOutputDpi(dpi)
        size = QSize(round(pw / 25.4 * dpi), round(ph / 25.4 * dpi))
        ms.setOutputSize(size)
        ms.setBackgroundColor(prj.backgroundColor())
        ms.setLayerStyleOverrides(styles)
        ms.setFlag(QgsMapSettings.DrawLabeling, True)
        ms.setFlag(QgsMapSettings.Antialiasing, True)
        ms.setFlag(QgsMapSettings.DrawSelection, False)   # 선택 노란색은 그림에 안 넣음
        tr = QgsCoordinateTransform(src.sourceCrs(), crs, context.transformContext())
        base = re.sub(r'[\\/:*?"<>|]', '_', lyr.name() if lyr else 'capture')
        feats = list(src.getFeatures())
        text = lambda f: str(f[name_f]).strip() if name_f and f[name_f] not in (None, '') and str(f[name_f]) != 'NULL' else ''
        if name_f:   # 기준 필드 값 순서 (숫자는 숫자대로: 2 < 10, 빈 값은 맨 뒤)
            feats.sort(key=lambda f: (text(f) == '', [(0, int(s), '') if s.isdigit() else (1, 0, s) for s in re.split(r'(\d+)', text(f))]))
        solo = self.solo(lyr) if only and lyr and lyr in layers else None
        if solo:
            layers = [solo if x == lyr else x for x in layers]
        pool, jobs = ThreadPoolExecutor(2), []   # PNG 저장은 뒤에서 · 다음 그림을 바로 그림
        used, n = set(), 0
        for i, f in enumerate(feats):
            if feedback.isCanceled():
                break
            g = QgsGeometry(f.geometry())
            if g.isEmpty():
                continue
            if solo:
                solo.dataProvider().truncate()
                solo.dataProvider().addFeatures([f])
            g.transform(tr)
            title = text(f)
            fn = re.sub(r'[\\/:*?"<>|\s]+', ' ', title).strip() or f'{base}_{i + 1:03d}'
            k, j = fn, 2
            while k.lower() in used:   # 같은 이름 → _2, _3
                k, j = f'{fn}_{j}', j + 1
            used.add(k.lower())
            scale = self.frame(ms, g.boundingBox(), fixed, margin)
            extra = ([self.mask(ms.visibleExtent(), g, crs, ms.backgroundColor(), alpha)] if alpha else []) + ([self.outline(g, crs)] if on['OUTLINE'] else [])
            ms.setLayers(extra[::-1] + layers)
            job = QgsMapRendererParallelJob(ms)   # 레이어마다 따로 그려 합침 (한 줄로 그리던 것보다 빠름)
            loop = QEventLoop()
            job.finished.connect(loop.quit)
            job.start()
            if job.isActive():
                loop.exec_()
            img = job.renderedImage().convertToFormat(QImage.Format_RGB32)
            img.setDotsPerMeterX(round(dpi / 0.0254))
            img.setDotsPerMeterY(round(dpi / 0.0254))
            p = QPainter(img)
            self.marks(p, size, dpi, scale, on, title, crs)
            p.end()
            path = os.path.join(folder, k + '.png')
            jobs.append((path, pool.submit(img.save, path, 'PNG', 75)))   # 75 = 압축 약하게 (빠름 · 파일 조금 큼)
            if on['PGW']:
                e, u = ms.visibleExtent(), ms.mapUnitsPerPixel()
                with open(os.path.join(folder, k + '.pgw'), 'w') as w:
                    w.write(f'{u}\n0\n0\n{-u}\n{e.xMinimum() + u / 2}\n{e.yMaximum() - u / 2}\n')
                with open(os.path.join(folder, k + '.prj'), 'w') as w:
                    w.write(crs.toWkt(QgsCoordinateReferenceSystem.WKT1_ESRI))
            n += 1
            feedback.setProgress((i + 1) / len(feats) * 100)
            feedback.pushInfo(f'{i + 1} / {len(feats)} · {k}.png · 1:{scale:,}')
        pool.shutdown(wait=True)
        bad = [p for p, j in jobs if not j.result()]
        if bad:
            raise QgsProcessingException(f'저장 실패 {len(bad)}장 · {bad[0]}')
        feedback.pushInfo(f'완료 · {n}장 · {folder}')
        if n:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        return {'FOLDER': folder, 'COUNT': n}

    def frame(self, ms, box, fixed, margin):
        """객체 범위(+여백)에 맞춘 뒤 축척을 정해 그 축척대로 범위를 다시 잡음 → 실제 축척"""
        c = box.center()
        if box.width() == 0 and box.height() == 0:   # 점: 범위가 없음 → 자동이면 1:1,000
            box = QgsRectangle(c.x() - 1, c.y() - 1, c.x() + 1, c.y() + 1)
            want = fixed or 1000
        else:
            box = QgsRectangle(box)
            box.grow(max(box.width(), box.height()) * margin / 2)
            want = fixed
        ms.setExtent(box)
        s0 = ms.scale()
        if not want:
            want = next((s for s in self.STD if s >= s0 * 0.999), math.ceil(s0 / 1e6) * 1e6)
        r = QgsRectangle(box)
        r.scale(want / s0, c)
        ms.setExtent(r)
        return int(round(want))

    @staticmethod
    def outline(g, crs):
        kind = 'Point' if g.type() == QgsWkbTypes.PointGeometry else 'LineString' if g.type() == QgsWkbTypes.LineGeometry else 'Polygon'
        lyr = QgsVectorLayer(kind + '?crs=' + crs.authid(), 'outline', 'memory')
        ft = QgsFeature()
        ft.setGeometry(g)
        lyr.dataProvider().addFeatures([ft])
        sym = {'Point': lambda: QgsMarkerSymbol.createSimple({'name': 'circle', 'color': '0,0,0,0', 'outline_color': '#f2c200', 'outline_width': '1', 'size': '6'}),
               'LineString': lambda: QgsLineSymbol.createSimple({'color': '#f2c200', 'width': '1.2'}),
               'Polygon': lambda: QgsFillSymbol.createSimple({'style': 'no', 'outline_color': '#f2c200', 'outline_width': '1.2'})}[kind]()
        lyr.setRenderer(QgsSingleSymbolRenderer(sym))
        return lyr

    @staticmethod
    def solo(lyr):
        """「대상 객체만」: 같은 스타일 · 라벨의 임시 레이어 (객체마다 그 하나만 담아 원래 레이어 대신 그림)"""
        m = QgsVectorLayer(QgsWkbTypes.displayString(lyr.wkbType()), lyr.name(), 'memory')
        m.setCrs(lyr.crs())
        m.dataProvider().addAttributes(lyr.fields().toList())
        m.updateFields()
        m.setRenderer(lyr.renderer().clone())
        if lyr.labeling():
            m.setLabeling(lyr.labeling().clone())
        m.setLabelsEnabled(lyr.labelsEnabled())
        m.setOpacity(lyr.opacity())
        return m

    @staticmethod
    def mask(ext, g, crs, color, alpha):
        lyr = QgsVectorLayer('Polygon?crs=' + crs.authid(), 'mask', 'memory')
        big = QgsRectangle(ext)
        big.grow(max(ext.width(), ext.height()))
        ft = QgsFeature()
        ft.setGeometry(QgsGeometry.fromRect(big).difference(g) if g.type() == QgsWkbTypes.PolygonGeometry else QgsGeometry.fromRect(big).difference(g.buffer(ext.width() / 40, 8)))
        lyr.dataProvider().addFeatures([ft])
        c = f'{color.red()},{color.green()},{color.blue()},{alpha}'
        lyr.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({'color': c, 'outline_style': 'no'})))
        return lyr

    @staticmethod
    def marks(p, size, dpi, scale, on, title, crs):
        """제목 · 방위표 · 축척 막대 · 좌표계 · 날짜 (mm 단위로 정해 dpi 로 바꿈 → 용지 · 해상도가 달라도 같은 크기)"""
        mm = dpi / 25.4
        W, H = size.width(), size.height()
        p.setRenderHint(QPainter.Antialiasing)
        pad = 5 * mm

        def font(pt, bold=False):
            fo = QFont()
            fo.setPixelSize(max(1, round(pt * dpi / 72)))
            fo.setBold(bold)
            p.setFont(fo)
            return p.fontMetrics()

        def box(r):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 230))
            p.drawRect(r)

        if on['TITLE'] and title:
            fm = font(14, True)
            r = QRectF(pad, pad, fm.horizontalAdvance(title) + 4 * mm, fm.height() + 2 * mm)
            box(r)
            p.setPen(QColor('#111'))
            p.drawText(r, Qt.AlignCenter, title)
        if on['NORTH']:
            x, y, s = W - pad - 4 * mm, pad, 4 * mm
            p.setPen(Qt.NoPen)
            p.setBrush(QColor('#222'))
            p.drawPolygon(QPolygonF([QPointF(x, y), QPointF(x + s, y + 3 * s), QPointF(x, y + 2.3 * s), QPointF(x - s, y + 3 * s)]))
            font(9, True)
            p.setPen(QColor('#222'))
            p.drawText(QRectF(x - 3 * mm, y + 3 * s, 6 * mm, 5 * mm), Qt.AlignCenter, 'N')
        if on['SCALEBAR']:
            mpp = scale * 25.4 / dpi / 1000   # 그림 1픽셀 = 실제 m
            target = W * 0.18 * mpp
            e = 10 ** math.floor(math.log10(target))
            L = max(m * e for m in (1, 2, 5) if m * e <= target)
            px = L / mpp
            unit = (lambda v: f'{v / 1000:g} km') if L >= 1000 else (lambda v: f'{v:g} m')
            fm = font(8)
            lab = f'1:{scale:,}'
            r = QRectF(pad, H - pad - 11 * mm, px + fm.horizontalAdvance(lab) + 10 * mm, 11 * mm)
            box(r)
            bx, by, bh = pad + 3 * mm, H - pad - 4 * mm, 1.6 * mm
            p.setPen(QPen(QColor('#222'), max(1, 0.2 * mm)))
            p.setBrush(QColor('#222'))
            p.drawRect(QRectF(bx, by, px / 2, bh))
            p.setBrush(QColor('#fff'))
            p.drawRect(QRectF(bx + px / 2, by, px / 2, bh))
            for t, xx in (('0', bx), (unit(L / 2), bx + px / 2), (unit(L), bx + px)):
                p.drawText(QRectF(xx - 15 * mm, by - 5.5 * mm, 30 * mm, 5 * mm), Qt.AlignCenter, t)
            font(10, True)
            p.drawText(QRectF(bx + px + 4 * mm, by - 3 * mm, 40 * mm, 7 * mm), Qt.AlignLeft | Qt.AlignVCenter, lab)
        if on['FOOTER']:
            t = f'{crs.authid()} · {date.today():%Y-%m-%d} · 좌표랩'
            fm = font(7)
            r = QRectF(W - pad - fm.horizontalAdvance(t) - 3 * mm, H - pad - fm.height() - 1.5 * mm, fm.horizontalAdvance(t) + 3 * mm, fm.height() + 1.5 * mm)
            box(r)
            p.setPen(QColor('#444'))
            p.drawText(r, Qt.AlignCenter, t)


class Land(Base):
    """레이어 객체마다 그 필지의 용도지역 · 공시지가 · 소유 구분 … (PRO · 서버가 브이월드 토지특성 · 토지이용계획 · 토지소유 조회)"""
    OUT = [('PNU', 'pnu', 0), ('용도지역', 'use', 0), ('지역지구', 'zones', 0), ('지목', 'jimok', 0), ('면적_㎡', 'area', 1), ('공시지가', 'price', 1),
           ('기준년도', 'year', 0), ('공시지가_추이', 'trend', 0), ('이용상황', 'sit', 0), ('도로접면', 'road', 0), ('지형높이', 'height', 0),
           ('지형형상', 'shape', 0), ('소유구분', 'owner', 0), ('토지_오류', 'error', 0)]
    BATCH, MAX = 200, 5000

    def name(self):
        return 'land'

    def displayName(self):
        return '5. 토지 정보 붙이기 (PRO)'

    def shortHelpString(self):
        return ('입력: 필지 · 건물 · 점 레이어 (선택한 객체만 가능)\n'
                '기준: PNU 필드가 있으면 그 필지, 없으면 객체 위 한 점이 든 필지\n'
                '출력: 원래 필드 + 용도지역 · 지역지구 · 지목 · 면적 · 공시지가(최근 · 5년 추이) · 이용상황 · 도로접면 · 지형 · 소유구분\n'
                '자료: 국토교통부 토지특성 · 토지이용계획 · 토지소유 (브이월드, 30일 캐시)\n'
                f'한도: 1회 {self.MAX:,}객체 · 하루 20,000필지 · 조건: PRO')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '입력 레이어', [QgsProcessing.TypeVectorAnyGeometry]))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어'))

    def processAlgorithm(self, params, context, feedback):
        need_pro('토지 정보', feedback)
        src = self.parameterAsSource(params, 'INPUT', context)
        feats = list(src.getFeatures())
        if len(feats) > self.MAX:
            raise QgsProcessingException(f'객체 {len(feats):,}개 · 1회 최대 {self.MAX:,}개 (선택한 객체만으로 나눠 실행)')
        fields = QgsFields(src.fields())
        names = []
        for n, _, num in self.OUT:
            k = n if fields.indexOf(n) < 0 else n + '_토지'
            names.append(k)
            fields.append(QgsField(k, QVariant.Double if num else QVariant.String))
        pf = next((n for n in src.fields().names() if n.lower() == 'pnu'), None)
        tr = QgsCoordinateTransform(src.sourceCrs(), UTMK, context.transformContext())
        ask = []   # (번호, pnu | None, 점 | None)
        for i, f in enumerate(feats):
            v = str(f[pf]).strip() if pf and f[pf] not in (None, '') else ''
            if len(v) == 19 and v.isdigit():
                ask.append((i, v, None))
            elif not f.geometry().isEmpty():
                p = f.geometry().pointOnSurface()
                p.transform(tr)
                ask.append((i, None, [round(p.asPoint().x(), 1), round(p.asPoint().y(), 1)]))
        got = {}
        for kind in ('pnus', 'points'):
            part = [a for a in ask if (a[1] if kind == 'pnus' else a[2])]
            for s in range(0, len(part), self.BATCH):
                if feedback.isCanceled():
                    break
                chunk = part[s:s + self.BATCH]
                try:
                    res = api.call('/api/land', {kind: [a[1] if kind == 'pnus' else a[2] for a in chunk]}, feedback)
                except api.ApiError as e:
                    raise QgsProcessingException(f'토지 정보 · {e}')
                for a, r in zip(chunk, res.get('results') or []):
                    got[a[0]] = r
                feedback.setProgress(len(got) / max(len(ask), 1) * 100)
                feedback.pushInfo(f'{len(got):,} / {len(ask):,}')
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, src.wkbType(), src.sourceCrs())
        ok = 0
        for i, f in enumerate(feats):
            r = got.get(i) or {}
            vals = []
            for n, k, num in self.OUT:
                v = r.get(k)
                if k == 'zones':
                    v = ' · '.join(v or [])
                elif k == 'trend':
                    v = ' · '.join(f'{y} {p:,}' for y, p in v or [])
                vals.append(number(v) if num else (str(v) if v not in (None, '') else ''))
            ok += bool(r) and not r.get('error')
            o = QgsFeature(fields)
            o.setGeometry(f.geometry())
            o.setAttributes(list(f.attributes()) + vals)
            sink.addFeature(o, QgsFeatureSink.FastInsert)
        feedback.pushInfo(f'완료 · {ok:,} / {len(feats):,}필지 조회')
        return {'OUTPUT': dest, 'COUNT': ok}


class Bounds(Base):
    """시도 · 시군구 · 읍면동 · 법정리 경계 (PRO): 범위 · 이름으로 골라 폴리곤 레이어"""

    def name(self):
        return 'bounds'

    def displayName(self):
        return '6. 행정구역 경계 (PRO)'

    def shortHelpString(self):
        return ('단계: 시도 · 시군구 · 읍면동(행정동) · 법정리\n'
                '범위: 사각형 (▾ → 지도 캔버스에서 그리기 · 현재 화면) · 비우면 전국\n'
                '이름: 쉼표로 여러 개 (예: 대구광역시 중구, 대구광역시 남구) · 범위와 같이 쓰면 둘 다 맞는 것\n'
                '법정리: 범위나 이름(시도 이름 포함)이 필요\n'
                '출력: 코드 · 이름 · 시도 · 시군구 · 읍면동 · 면적 (EPSG:4326)\n'
                '자료: 좌표랩 경계 파일을 이 PC 에 30일 보관 · 조건: PRO')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterEnum('LEVEL', '단계', [lv[0] for lv in bounds.LEVELS], defaultValue=2))
        self.addParameter(QgsProcessingParameterExtent('EXTENT', '범위 (비우면 전국)', optional=True))
        self.addParameter(QgsProcessingParameterString('NAMES', '이름 (쉼표로 여러 개)', optional=True))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPolygon))

    def processAlgorithm(self, params, context, feedback):
        need_pro('행정구역 경계', feedback)
        level = self.parameterAsEnum(params, 'LEVEL', context)
        rect = self.parameterAsExtent(params, 'EXTENT', context, WGS84) if params.get('EXTENT') not in (None, '') else None
        names = self.parameterAsString(params, 'NAMES', context).split(',')
        try:
            items = bounds.load(level, rect, names, feedback)
        except api.ApiError as e:
            raise QgsProcessingException(str(e))
        fields = QgsFields()
        for n, t in bounds.FIELDS:
            fields.append(QgsField(n, t))
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, QgsWkbTypes.MultiPolygon, WGS84)
        for a, g in items:
            o = QgsFeature(fields)
            g = QgsGeometry(g)
            g.convertToMultiType()
            o.setGeometry(g)
            o.setAttributes(a)
            sink.addFeature(o, QgsFeatureSink.FastInsert)
        feedback.pushInfo(f'{bounds.LEVELS[level][0]} {len(items):,}개')
        Style.attach(context, dest, None)
        return {'OUTPUT': dest, 'COUNT': len(items)}


class Provider(QgsProcessingProvider):
    def id(self):
        return 'coordlab'

    def name(self):
        return '좌표랩'

    def icon(self):
        return ICON

    def loadAlgorithms(self):
        self.addAlgorithm(Geocode())
        self.addAlgorithm(Reverse())
        self.addAlgorithm(Area())
        self.addAlgorithm(Capture())
        self.addAlgorithm(Land())
        self.addAlgorithm(Bounds())
