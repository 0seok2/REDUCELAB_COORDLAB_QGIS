"""프로세싱 툴박스 「좌표랩」: 주소 → 좌표 · 좌표 → 주소"""
import os

from qgis.core import (QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFeatureSink,
                       QgsField, QgsFields, QgsGeometry, QgsMarkerSymbol, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm,
                       QgsProcessingException, QgsProcessingLayerPostProcessorInterface, QgsProcessingParameterBoolean,
                       QgsProcessingParameterCrs, QgsProcessingParameterEnum, QgsProcessingParameterFeatureSink,
                       QgsProcessingParameterFeatureSource, QgsProcessingParameterField, QgsProcessingParameterNumber,
                       QgsProcessingProvider, QgsProcessingUtils, QgsProject, QgsRendererCategory, QgsWkbTypes)
from qgis.PyQt.QtCore import QVariant
from qgis.PyQt.QtGui import QIcon

from . import api

WGS84 = QgsCoordinateReferenceSystem('EPSG:4326')
GEO = [('level', '매칭결과'), ('note', '변환사유'), ('road_addr', '도로명주소'), ('jibun_addr', '지번주소'), ('bld_nm', '건물명'), ('zip', '우편번호'),
       ('sido', '시도'), ('sigungu', '시군구'), ('hjd_nm', '행정동'), ('bjd_cd', '법정동코드'), ('mgt_no', '건물관리번호')]
REV = [('road_addr', '도로명주소_좌표'), ('jibun_addr', '지번주소_좌표'), ('bld_nm', '건물명_좌표'), ('zip', '우편번호_좌표'), ('level', '찾은방식'), ('distance_m', '거리m')]
ICON = QIcon(os.path.join(os.path.dirname(__file__), 'icon.png'))


class Style(QgsProcessingLayerPostProcessorInterface):
    """결과 레이어를 매칭결과별 색으로"""
    keep = []

    def __init__(self, field):
        super().__init__()
        self.field = field

    def postProcessLayer(self, layer, context, feedback):
        cats = []
        seen = set(layer.uniqueValues(layer.fields().indexOf(self.field)))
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
        return '주소 → 좌표'

    def shortHelpString(self):
        return ('행정안전부 도로명주소 자료로 건물 단위 좌표를 찾습니다.\n\n'
                '매칭결과: 정확 · 근사번지 · 건물명 · 도로중심 · 유사도로명 · 읍면동중심 등\n\n'
                '찾은 건만 사용량에 셉니다. 키가 없으면 이 PC 에서 처음 10,000건을 체험할 수 있습니다 (메뉴 › 플러그인 › 좌표랩 › 설정).')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '입력 레이어 (CSV · 엑셀 표도 됨)', [QgsProcessing.TypeVector]))
        self.addParameter(QgsProcessingParameterField('FIELD', '주소 필드', parentLayerParameterName='INPUT', type=QgsProcessingParameterField.String))
        self.addParameter(QgsProcessingParameterEnum('BASIS', '좌표 위치', self.BASIS, defaultValue=0))
        self.addParameter(QgsProcessingParameterCrs('CRS', '출력 좌표계', defaultValue=api.setting('crs', 'EPSG:5179')))
        self.addParameter(QgsProcessingParameterBoolean('KEEP', '찾지 못한 행도 남기기 (좌표 비움)', defaultValue=True))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPoint))

    def processAlgorithm(self, params, context, feedback):
        src = self.parameterAsSource(params, 'INPUT', context)
        field = self.parameterAsString(params, 'FIELD', context)
        center = self.parameterAsEnum(params, 'BASIS', context) == 0
        crs = self.parameterAsCrs(params, 'CRS', context)
        keep = self.parameterAsBool(params, 'KEEP', context)
        fields = QgsFields(src.fields())
        names = set(fields.names())
        out_names = []
        for _, label in GEO:   # 같은 이름 열이 있으면 _1 을 붙임
            n, i = label, 1
            while n in names:
                n, i = f'{label}_{i}', i + 1
            names.add(n)
            out_names.append(n)
            fields.append(QgsField(n, QVariant.String))
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, QgsWkbTypes.Point, crs)
        tr = QgsCoordinateTransform(WGS84, crs, context.transformContext())
        feats = list(src.getFeatures())
        total, found = len(feats) or 1, 0
        for a, part in self.batches(feats):
            if feedback.isCanceled():
                break
            q = [str(f[field] or '').strip()[:300] for f in part]
            try:
                res = api.call('/api/geocode', {'q': q}, feedback)['results']
            except api.ApiError as e:
                if a == 0:
                    raise QgsProcessingException(str(e))
                feedback.reportError(f'{a:,}행부터 멈췄습니다: {e}. 여기까지 결과는 남깁니다.', True)
                break
            for f, g, text in zip(part, res, q):
                g = g or {}
                lon, lat = (g.get('clon'), g.get('clat')) if center and g.get('clon') is not None else (g.get('lon'), g.get('lat'))
                if lon is None and not keep:
                    continue
                o = QgsFeature(fields)
                o.setAttributes(f.attributes() + [None if not text else str(g.get(k) if g.get(k) is not None else '') for k, _ in GEO])
                if lon is not None:
                    found += 1
                    o.setGeometry(QgsGeometry.fromPointXY(tr.transform(QgsPointXY(lon, lat))))
                sink.addFeature(o, QgsFeatureSink.FastInsert)
            d = min(a + api.BATCH, len(feats))
            feedback.setProgress(d / total * 100)
            feedback.pushInfo(f'{d:,} / {len(feats):,}행 · 찾음 {found / d * 100:.1f}%')
        Style.attach(context, dest, out_names[0])
        return {'OUTPUT': dest, 'FOUND': found}


class Reverse(Base):
    def name(self):
        return 'reverse'

    def displayName(self):
        return '좌표 → 주소'

    def shortHelpString(self):
        return ('점 레이어의 각 점에 그 자리 건물 주소를 붙입니다. 건물이 없으면 필지 지번, 그것도 없으면 정한 거리 안의 가장 가까운 건물.\n\n'
                '찾은방식: 건물 · 필지 · 지번 · 인접 · 실패')

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource('INPUT', '점 레이어', [QgsProcessing.TypeVectorPoint]))
        self.addParameter(QgsProcessingParameterNumber('RADIUS', '가장 가까운 건물을 찾을 거리 (m)', QgsProcessingParameterNumber.Integer,
                                                       int(api.setting('radius', 300)), minValue=1, maxValue=5000))
        self.addParameter(QgsProcessingParameterFeatureSink('OUTPUT', '결과 레이어', QgsProcessing.TypeVectorPoint))

    def processAlgorithm(self, params, context, feedback):
        src = self.parameterAsSource(params, 'INPUT', context)
        radius = self.parameterAsInt(params, 'RADIUS', context)
        fields = QgsFields(src.fields())
        out_names = []
        for _, label in REV:
            n = label if fields.indexOf(label) < 0 else label + '_1'
            out_names.append(n)
            fields.append(QgsField(n, QVariant.Double if label == '거리m' else QVariant.String))
        sink, dest = self.parameterAsSink(params, 'OUTPUT', context, fields, src.wkbType(), src.sourceCrs())
        tr = QgsCoordinateTransform(src.sourceCrs(), WGS84, context.transformContext())
        feats = list(src.getFeatures())
        total = len(feats) or 1
        for a, part in self.batches(feats):
            if feedback.isCanceled():
                break
            pts = []
            for f in part:
                g = f.geometry()
                p = tr.transform(g.centroid().asPoint()) if g and not g.isEmpty() else None
                pts.append([round(p.x(), 7), round(p.y(), 7)] if p else [0, 0])
            try:
                res = api.call('/api/nearby', {'points': pts, 'radius': radius}, feedback)['results']
            except api.ApiError as e:
                if a == 0:
                    raise QgsProcessingException(str(e))
                feedback.reportError(f'{a:,}행부터 멈췄습니다: {e}. 여기까지 결과는 남깁니다.', True)
                break
            for f, g in zip(part, res):
                g = g or {'level': '실패'}
                o = QgsFeature(fields)
                o.setGeometry(f.geometry())
                o.setAttributes(f.attributes() + [g.get(k) if k == 'distance_m' else str(g.get(k) or '') for k, _ in REV])
                sink.addFeature(o, QgsFeatureSink.FastInsert)
            feedback.setProgress(min(a + api.BATCH, len(feats)) / total * 100)
        Style.attach(context, dest, out_names[4])
        return {'OUTPUT': dest}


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
