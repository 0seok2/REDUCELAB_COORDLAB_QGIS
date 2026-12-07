"""좌표랩 서버 호출 (QGIS 네트워크 설정 · 프록시를 그대로 씀). 엑셀 추가 기능과 같은 API:
키가 없으면 이 PC 의 기기 ID 로 체험 10,000건, 내 계정 API 키를 넣으면 그 계정 한도"""
import json
import os
import secrets

from qgis.core import QgsBlockingNetworkRequest, QgsNetworkAccessManager, QgsSettings
from qgis.PyQt.QtCore import QByteArray, QStandardPaths, QUrl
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


DL = os.path.join(QStandardPaths.writableLocation(QStandardPaths.DownloadLocation) or os.path.expanduser('~'), 'coordlab capture')   # 저장 폴더 기본값


def folder():
    """설정 탭 「저장 폴더」 (캡처 · 위치도 · 엑셀) · 비우면 다운로드 폴더 안 coordlab capture"""
    return setting('folder') or DL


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
        return data, msg or {429: '사용 한도 초과 · 요청 과다 (429)', 403: '서버 거부 (403)', 503: '서버 점검 중 (503)'}.get(status)             or errmsg or f'HTTP {status}'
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


def plan_text(r):
    """/api/license 응답 → 'PRO · 오늘 274 / 1,000' · '체험판 · 274 / 10,000'"""
    used, lim = int(r.get('used') or 0), int(r.get('limit') or 0)
    if r.get('key') and r.get('plan') not in (None, 'free'):
        return f"{str(r.get('plan')).upper()} · 오늘 {used:,} / {lim:,}" + (f" · {r.get('name')}" if r.get('name') else '')
    return f"{'무료 회원' if r.get('key') else '체험판'} · {used:,} / {lim:,}"


def quota():
    """(한 줄, 잔여 건수 · 모르면 None) — 실행 전 · 후 로그"""
    try:
        r = call('/api/license')
    except ApiError as e:
        return f'사용량 조회 실패 · {e}', None
    left = max(0, int(r.get('limit') or 0) - int(r.get('used') or 0))
    return f'{plan_text(r)} · 잔여 {left:,}', left


def download(path, feedback=None):
    """사이트 파일 그대로 받기 (경계 GeoJSON 등) → bytes"""
    br = QgsBlockingNetworkRequest()
    if br.get(QNetworkRequest(QUrl(SITE + path)), True, feedback) != QgsBlockingNetworkRequest.NoError:
        raise ApiError(f'받기 실패 · {path} · {br.errorMessage()}')
    return bytes(br.reply().content())
