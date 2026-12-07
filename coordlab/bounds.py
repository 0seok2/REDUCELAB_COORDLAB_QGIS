"""행정구역 경계 (누구나 · 패널 배경지도 메뉴): 좌표랩 사이트의 시도 · 시군구 · 읍면동 · 법정리 경계(GeoJSON, EPSG:4326)를 받아 이 PC 에 30일 보관 → 범위 · 이름으로 골라 레이어로"""
import os
import time

from qgis.core import (QgsApplication, QgsFeature, QgsFeatureRequest, QgsField, QgsFillSymbol, QgsGeometry, QgsPalLayerSettings, QgsSingleSymbolRenderer,
                       QgsTextFormat, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtCore import QVariant
from qgis.PyQt.QtGui import QColor

from . import api

LEVELS = [('시도', 'sido.geojson'), ('시군구', 'sgg.geojson'), ('읍면동 (행정동)', 'emd.geojson'), ('법정리', 'li/{}.geojson')]
FIELDS = [('코드', QVariant.String), ('이름', QVariant.String), ('시도', QVariant.String), ('시군구', QVariant.String), ('읍면동', QVariant.String),
          ('면적_㎡', QVariant.Double)]
TAG = 'coordlab_bound'
KEEP = 30 * 86400


def get(name, feedback=None):
    """사이트 /data/{name} → 이 PC 사본 경로 (30일 지나면 다시 받음)"""
    d = os.path.join(QgsApplication.qgisSettingsDirPath(), 'coordlab')
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name.replace('/', '_'))
    if not (os.path.exists(path) and time.time() - os.path.getmtime(path) < KEEP):
        data = api.download('/data/' + name, feedback)
        with open(path + '.part', 'wb') as w:
            w.write(data)
        os.replace(path + '.part', path)
    return path


def attrs(level, p):
    g = lambda k: str(p[k]) if k in p.fields().names() and p[k] not in (None, '') else ''
    return [(g('sidocd'), g('sidonm'), g('sidonm'), '', ''), (g('sggcd'), g('sggnm'), g('sidonm'), g('sggnm'), ''),
            (g('emdcd'), g('emdnm'), g('sidonm'), g('sggnm'), g('emdnm')), (g('cd'), g('linm'), g('sidonm'), g('sggnm'), g('emdnm'))][level]


def _feats(path, rect):
    lyr = QgsVectorLayer(path, 'b', 'ogr')
    if not lyr.isValid():
        raise api.ApiError(f'경계 파일 열기 실패 · {os.path.basename(path)}')
    return lyr.getFeatures(QgsFeatureRequest().setFilterRect(rect) if rect else QgsFeatureRequest())


def hit(names, a):
    """이름 '대구광역시 중구' → 낱말이 모두 시도 · 시군구 · 읍면동 · 이름 안에"""
    s = ' '.join(a[1:5])
    return any(all(w in s for w in n.split()) for n in names)


def load(level, rect=None, names=None, feedback=None):
    """rect: QgsRectangle(EPSG:4326) · names: ['대구광역시 중구', …] → [(속성들, 도형)]"""
    names = [n.strip() for n in names or [] if n.strip()]
    if level == 3:   # 법정리는 시도별 파일 → 범위 · 이름에 걸친 시도만
        if not rect and not names:
            raise api.ApiError('법정리는 범위나 이름이 필요 (전국은 너무 큼)')
        codes = [a[0] for a in (attrs(0, f) for f in _feats(get('sido.geojson', feedback), rect)) if not names or any(a[1] in n or n.split()[0] in a[1] for n in names)]
        files = [LEVELS[3][1].format(c) for c in codes]
    else:
        files = [LEVELS[level][1]]
    box = QgsGeometry.fromRect(rect) if rect else None
    out = []
    for fn in files:
        for f in _feats(get(fn, feedback), rect):
            a = attrs(level, f)
            g = f.geometry()
            if (names and not hit(names, a)) or g.isEmpty() or (box and not g.intersects(box)):
                continue
            area = f['area'] if 'area' in f.fields().names() else None
            out.append((list(a) + [float(area) if area not in (None, '') else None], g))
    return out


def layer(level, items):
    """[(속성들, 도형)] → 「좌표랩_경계 · 읍면동」 메모리 레이어 (보라 점선 · 이름 라벨)"""
    lyr = QgsVectorLayer('MultiPolygon?crs=EPSG:4326', f'좌표랩_경계 · {LEVELS[level][0].split()[0]}', 'memory')
    lyr.dataProvider().addAttributes([QgsField(n, t) for n, t in FIELDS])
    lyr.updateFields()
    fs = []
    for a, g in items:
        f = QgsFeature(lyr.fields())
        g = QgsGeometry(g)
        g.convertToMultiType()
        f.setGeometry(g)
        f.setAttributes(a)
        fs.append(f)
    lyr.dataProvider().addFeatures(fs)
    lyr.updateExtents()
    style(lyr)
    lyr.setCustomProperty(TAG, level)
    return lyr


def style(lyr):
    lyr.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({'style': 'no', 'outline_color': '#6d28d9', 'outline_width': '0.5', 'outline_style': 'dash'})))
    lab = QgsPalLayerSettings()
    lab.fieldName = '이름'
    lab.placement = QgsPalLayerSettings.Horizontal
    fmt = QgsTextFormat()
    fmt.setColor(QColor('#6d28d9'))
    fmt.setSize(8)
    buf = fmt.buffer()
    buf.setEnabled(True)
    buf.setColor(QColor('#ffffff'))
    fmt.setBuffer(buf)
    lab.setFormat(fmt)
    lyr.setLabeling(QgsVectorLayerSimpleLabeling(lab))
    lyr.setLabelsEnabled(True)
