# 좌표랩 (CoordLab) — QGIS plugin

Korean address geocoding for QGIS, backed by the [좌표랩](https://geocoding.anytoolbox.co.kr) service.

- **주소 → 좌표** (Processing › 좌표랩): address field → point layer with match level, road/lot address, building name, postal code. Styled by match level.
- **좌표 → 주소** (Processing › 좌표랩): point layer → nearest building address and distance.
- **Locator search**: type `zl 판교역로 166` in the QGIS search bar (Ctrl+K) to jump to an address.
- **Settings** (Plugins › 좌표랩 › 설정…): API key, today's usage, default CRS, search radius.

## Usage and cost
No key needed to try: each PC gets a one-time trial of 10,000 rows. Heavier use needs a paid 좌표랩 plan; put the API key from 내 계정 into Settings. Only address / coordinate text is sent to `geocoding.anytoolbox.co.kr`; the server does not store it. See the [help page](https://geocoding.anytoolbox.co.kr/help.html#qgis) and [privacy policy](https://geocoding.anytoolbox.co.kr/privacy.html).

## Install
QGIS › Plugins › Manage and Install Plugins › search "좌표랩", or download the zip from the help page and use "Install from ZIP". QGIS 3.22+.

## Development
The plugin folder is `coordlab/`. Zip it (folder included, without `__pycache__`) to install or upload to plugins.qgis.org.

Issues and questions: GitHub issues or reducelab@naver.com

## License
GPL-2.0-or-later (see LICENSE).
