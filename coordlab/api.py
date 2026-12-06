"""좌표랩 서버 호출 (QGIS 네트워크 설정 · 프록시를 그대로 씀). 엑셀 추가 기능과 같은 API:
키가 없으면 이 PC 의 기기 ID 로 체험 10,000건, 내 계정 API 키를 넣으면 그 계정 한도"""
import json
import secrets

from qgis.core import QgsBlockingNetworkRequest, QgsNetworkAccessManager, QgsSettings
from qgis.PyQt.QtCore import QByteArray, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

SITE = 'https://geocoding.anytoolbox.co.kr'
BATCH = 1000
S = 'coordlab/'
LEVELS = [('정확', '#16a34a'), ('옛주소', '#0d9488'), ('필지', '#65a30d'), ('근사번지', '#d97706'), ('건물명', '#7c3aed'), ('도로중심', '#a16207'),
          ('유사도로명', '#2f6bff'), ('유사지명', '#60a5fa'), ('리중심', '#94a3b8'), ('읍면동중심', '#64748b'), ('시군구중심', '#475569'),
          ('건물', '#16a34a'), ('지번', '#a3a3a3'), ('인접', '#0891b2'), ('실패', '#dc2626')]


def setting(k, default=''):
    return QgsSettings().value(S + k, default)


def set_setting(k, v):
    QgsSettings().setValue(S + k, v)


def device():
    """이 PC 의 설치 ID (엑셀과 같은 모양 ZL-XXXX-XXXX-XXXX-XXXX). 체험 사용량을 기기별로 셈"""
    d = setting('device')
    if not d:
        h = secrets.token_hex(8).upper()
        d = 'ZL-' + '-'.join(h[i:i + 4] for i in range(0, 16, 4))
        set_setting('device', d)
    return d


class ApiError(Exception):
    pass


def _req(path):
    req = QNetworkRequest(QUrl(SITE + path))
    req.setRawHeader(b'x-device', device().encode())
    req.setRawHeader(b'x-app', b'qgis')
    key = setting('key').strip()
    if key:
        req.setRawHeader(b'x-api-key', key.encode())
    return req


def _parse(raw, status, failed, errmsg):
    """(데이터, 오류 글 · 없으면 None)"""
    try:
        data = json.loads(raw.decode('utf-8')) if raw else {}
    except ValueError:
        data = {}
    if failed or status >= 400:
        msg = data.get('error') if isinstance(data, dict) else None
        return data, msg or {429: '사용 한도에 도달했거나 요청이 많습니다', 403: '좌표랩 서버가 요청을 거절했습니다', 503: '좌표랩 서버가 잠시 꺼져 있습니다'}.get(status)             or errmsg or f'HTTP {status}'
    return data, None


def call(path, body=None, feedback=None):
    req = _req(path)
    br = QgsBlockingNetworkRequest()
    if body is None:
        err = br.get(req, True, feedback)
    else:
        req.setHeader(QNetworkRequest.ContentTypeHeader, 'application/json')
        err = br.post(req, QByteArray(json.dumps(body, ensure_ascii=False).encode()), True, feedback)
    rep = br.reply()
    data, msg = _parse(bytes(rep.content()), rep.attribute(QNetworkRequest.HttpStatusCodeAttribute) or 0, err != QgsBlockingNetworkRequest.NoError, br.errorMessage())
    if msg:
        raise ApiError(msg)
    return data


_live = set()   # 응답을 기다리는 요청 (지워지지 않게 붙잡아 둠)


def call_async(path, body, done):
    """화면을 멈추지 않는 호출: 끝나면 done(데이터, 오류 글 · 없으면 None)"""
    req = _req(path)
    nam = QgsNetworkAccessManager.instance()
    if body is None:
        rep = nam.get(req)
    else:
        req.setHeader(QNetworkRequest.ContentTypeHeader, 'application/json')
        rep = nam.post(req, QByteArray(json.dumps(body, ensure_ascii=False).encode()))
    _live.add(rep)

    def fin():
        _live.discard(rep)
        data, msg = _parse(bytes(rep.readAll()), rep.attribute(QNetworkRequest.HttpStatusCodeAttribute) or 0, rep.error() != QNetworkReply.NoError, rep.errorString())
        rep.deleteLater()
        done(data, msg)
    rep.finished.connect(fin)


def quota():
    """(한 줄 안내, 남은 건수 · 모르면 None) — 실행 전 · 후 로그와 설정 창에 씀"""
    try:
        r = call('/api/license')
    except ApiError as e:
        return f'사용량을 확인하지 못했습니다: {e}', None
    used, lim = int(r.get('used') or 0), int(r.get('limit') or 0)
    left = max(0, lim - used)
    if r.get('key') and r.get('plan') not in (None, 'free'):
        return f"{r.get('name') or ''} · {str(r.get('plan')).upper()} · 오늘 {used:,} / {lim:,}건 · 남은 {left:,}건", left
    return f"{'무료 회원 키' if r.get('key') else '키 없음'} · 체험 {used:,} / {lim:,}건 · 남은 {left:,}건 (이 PC · 이 인터넷 주소 기준 한 번)", left
