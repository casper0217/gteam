# 아코맵 개발 시작

기본 화면(`/`)에서 통합 교내 길찾기를 사용할 수 있습니다. 기존 사진·영상
길안내와 식단은 `/classic/`, 3D 편집기는 `/classic/campus/3d`에서 열 수 있습니다.

동국대학교 서울캠퍼스 시설 검색과 건물 간 길찾기 프로젝트입니다. 기획서는 [동국길잡이](docs/동국길잡이.md)에서 확인할 수 있습니다.

## 1. 개발 환경

- Python 3.12
- `uv`로 Python 버전과 가상환경, 패키지 관리
- FastAPI 서버, NetworkX 경로 계산, pytest 계약 테스트
- 모델/API 키는 대화형 검색을 구현하는 단계에서 추가

### 최초 설정 (PowerShell)

```powershell
cd "C:\gteam"
$env:UV_CACHE_DIR = Join-Path $PWD ".uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD ".python-install"
uv python install 3.12
uv sync --python 3.12 --extra dev
```

### 검증

```powershell
cd "C:\gteam"
$env:UV_CACHE_DIR = Join-Path $PWD ".uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD ".python-install"
uv run pytest
```

`uv` 명령이 없으면 먼저 `winget install --id=astral-sh.uv -e`로 설치합니다. `.python-install`, `.venv`, `.uv-cache`는 이 노트북 전용이라 Git에 포함하지 않습니다.

## 2. 첫 개발 작업 범위

첫 단계는 화면/API 구현이 아니라 JSON 입력 계약과 그 계약을 확인하는 테스트입니다.

- `data/buildings.json`: 명진관 10건과 본관 15건의 시설 위치, 층, 검색 표현을 보관합니다. 각 시설의 source_refs는 data/sources.json의 학교 자료를 가리킵니다.
- `data/campus_graph.json`: 실제 연결을 답사·출처 확인하기 전까지 엣지를 비워 둡니다.
- `tests/fixtures/campus_graph_directional.json`: 테스트 전용 A·B·C 건물, 양방향 엣지 2개, 정방향 승인 조합 1개를 둡니다.
- `intent`와 `pending_slot`을 함께 저장하는 모호 후보 선택 테스트 케이스를 둡니다.
- `문이과대학 학사운영실`은 캠퍼스맵 원문 표기입니다. 검색 이름은 두 단과대학의 안내에 따라 문과‧이과대학 학사운영실로 등록했습니다.

## 3. 교내 길찾기 현황

시설 검색, 챗봇, 지도 경로 표시가 구현되어 있습니다. 학교 조사 자료에서 확인한 실내 연결과 제보 동선을 활용하며, 등록된 교내 보행로를 계산합니다. 현장 검수용 그래프에는 실제 보행 구간과 건물 사이의 경유 연결을 추가해야 합니다.

## 공식 캠퍼스맵 갱신

프로젝트 루트에서 다음 명령을 실행하면 학교 홈페이지가 현재 목록에 표시하는 건물·장소와 편의시설의 상세 카드를 다시 읽습니다.

```powershell
.\.venv\Scripts\python.exe tools\sync_campus_map.py
```

수집 결과는 `data/campus_map_snapshot.json`에 저장됩니다. 각 카드에는 학교 ID, 표시 번호, 분류, 좌표, 상세 안내, 사진 링크, 출처 URL이 있습니다. 층·운영시간 등은 학교가 기재한 카드 본문에서 확인할 수 있습니다. 목록 건수와 상세 응답의 ID가 일치하고 모든 카드를 읽은 뒤 파일을 교체합니다. 시설 검색용으로 검수한 항목은 `data/buildings.json`에서 관리합니다.

## FastAPI 앱 실행

```powershell
.\run-local.ps1
```

브라우저에서 `http://127.0.0.1:8000`에 접속합니다. 서버를 종료하려면 실행한 PowerShell 창에서 Ctrl+C를 누릅니다. 다른 포트가 필요하면 `.\run-local.ps1 -Port 8001`처럼 실행합니다.

스크립트는 `uv.lock`에 맞춰 가상환경을 준비합니다. 현재 브랜치에 FastAPI 소스가 없으면 로컬 `origin/main`의 코드를 `.local-run/`에 풀어서 실행합니다.

시설 검색은 기본 설정으로 실행할 수 있습니다. 카카오 기능을 연결하려면 `.env.example`을 참고해 `.env`에 `KAKAO_JAVASCRIPT_KEY`와 `KAKAO_REST_API_KEY`를 설정합니다. 카카오 JavaScript SDK에는 실제 접속 주소와 포트를 등록합니다.

## 정적 웹 앱 실행

```powershell
python tools/build_web.py
python -m http.server 8765 --bind 127.0.0.1 --directory web-dist
```

브라우저에서 `http://127.0.0.1:8765`에 접속하거나 빌드한 `web-dist/index.html`을 엽니다. 웹 소스는 `web/`에 있으며 시설·출처·보행 그래프는 `data/`의 검수 데이터를 사용합니다. 캠퍼스맵 스냅샷의 공식 좌표는 등록 건물의 지도 핀에 사용합니다. 데이터를 갱신한 뒤에는 빌드 명령을 다시 실행합니다.

Sites 배포용 체크아웃의 정적 파일은 `python tools/build_web.py --output dongguk-giljabi/dist`로 생성합니다.

Node.js에서 `node tests/web_contract.cjs`를 실행하면 빌드한 검색과 경로 계약을 확인할 수 있습니다.

## 다른 PC에서 실행

Git과 uv가 설치된 Windows에서 저장소 폴더를 열고 실행합니다.

```powershell
git pull --ff-only
Get-Item .\run-local.ps1
uv sync --locked --python 3.12
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

지도·항공뷰·거리뷰를 표시하려면 개인 .env에 카카오 JavaScript 키를 입력합니다. 보행 경로는 서버에 저장된 교내 데이터로 계산합니다. JavaScript 키 설정에서 http://127.0.0.1:8000 을 SDK 도메인으로 등록합니다.

```powershell
.\run-local.ps1
```

PowerShell 정책으로 스크립트 실행이 차단되면 아래 명령으로 서버를 시작할 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port 8000 --env-file .env
```

## 캠퍼스 로드뷰 조사 데이터

학교 캠퍼스맵의 건물·교문·야외 장소 42곳을 대상으로 대표 좌표에서 열리는 카카오 로드뷰를 조사했습니다. `docs/campus-roadview-survey.csv`에서 판독 기록을 보고, `data/campus_access_survey.json` 또는 `GET /campus/access-survey`로 데이터를 읽을 수 있습니다. `?building_id=B53`을 붙이면 혜화별관 한 곳을 조회합니다. 챗봇에는 ‘혜화별관 출입구’처럼 물어볼 수 있습니다.

`school_map_point`는 학교 지도의 장소 대표점입니다. 실제 문 좌표는 `entrance_point`에 기록합니다. 각 관찰은 출입문, 출입문 후보, 교문, 지형·표지, 주변 동선으로 구분합니다. 로드뷰에 표시된 촬영월과 출처 링크로 근거를 확인할 수 있습니다. 현재의 개방 여부와 무계단 접근성은 여전히 미확인입니다. `usable_as_route_node`가 false인 행은 경로 계산에 넣지 않습니다.

### 거리뷰와 항공뷰 교차 확인

`data/campus_corridor_survey.json`은 카카오 거리뷰·스카이뷰와 제공받은 네이버 위성화면을 대조한 캠퍼스 구간입니다. 기존 건물 ID로 출입구 조사 결과와 연결됩니다. 앱에서 `GET /campus/corridor-survey` 또는 `GET /campus/corridor-survey?building_id=B22`로 읽을 수 있습니다. 구간마다 영상에서 보인 형태, 지상에서 보인 구조물, 확인이 남은 연결을 기록했습니다. 촬영 시점과 실제 통행이 확인된 경로 선이 확보되면 캠퍼스 그래프에 등록할 수 있습니다.


### 건물 간 연결 통로 안내

챗봇에서 `문화관 3층에서 경영관 2층 가는 길`이라고 입력합니다. 챗봇은 학교 자료의 구름다리 연결층을 알려줍니다. 지도는 등록된 보행선을 표시하고, 출입구와의 연결이 미확인인 보행선은 점선으로 표시합니다. 보행선이 없는 경우 건물 위치와 확인된 학교 안내를 보여줍니다.

조사된 연결 통로를 길찾기에 쓰려면 `data/indoor_access.json`의 해당 연결에 `verification: "verified"`, `currently_open: true`, 측정한 `distance_m`, 양쪽 통로 입구를 잇는 GeoJSON `LineString`을 기록합니다. 출발·도착 층이 일치하고 보행 모드 조건에 맞는 경우 야외 경로와 비교합니다.

현장에서 확인한 보행 동선은 `data/campus_graph.json`의 엣지에 실제 길을 따라 측정·기록한 GeoJSON `LineString`으로 저장합니다. 좌표 순서는 `[경도, 위도]`입니다. 거리, 통행 방향, 출처와 확인일을 남깁니다. 두 구간이 같은 건물의 같은 층에서 실제로 이어지면 `from_junction`과 `to_junction`에 같은 접점 ID를 쓰고 지도 좌표를 맞춥니다. 층은 `from_floor`, `to_floor`에 기록하고, 계단·승강기처럼 층이 바뀌는 동선도 별도 구간으로 등록합니다. 알고리즘은 연결된 구간의 거리를 합산해 가장 짧은 후보를 계산합니다. 기존의 방향별 `verified_transitions`도 사용할 수 있습니다.

### 지도에서 출입구와 통로 저장하기

지도 오른쪽 아래 **조사 지점 표시**를 누르고 유형을 선택합니다. **출입구 점**은 문을 한 번 클릭합니다. **통로 선**은 시작점, 꺾이는 곳, 끝점을 차례로 클릭해 선을 그리고 **통로 저장**을 누릅니다. 위치별로 건물·문 이름, 층, 통행 조건을 아는 범위에서 메모한 뒤 **지점 저장**을 누릅니다. 저장한 점은 새로고침 후에도 남으며, 번호를 클릭하면 메모를 열고 수정할 수 있습니다. 조사 지점은 로컬 서버의 `data/campus_survey_points.sqlite3`에 저장되며, 검토한 뒤 길찾기 데이터에 반영합니다.

우선 확인할 구간은 **학술관 출구 → 상록원 입구**, **문화관 3층 출입점 → 구름다리 → 경영관 2층 출입점**, **정각교 → 만해관 연결층**입니다. 출입구 점과 함께 실제로 꺾이는 곳이나 장애물을 돌아가는 지점을 표시하면 경로선을 만들 수 있습니다. 정각교는 통로 양쪽의 현재 개방 여부도 확인합니다.

## 공개자료 기반 캠퍼스 이동 안내

`data/indoor_access.json`의 `connections`에는 건물 쌍과 확인된 층, `elevators`에는 승강기 안내, `documented_walks`에는 학교가 설명한 보행 동선을 저장합니다. 각 기록의 `source_refs`를 `sources`의 공식 자료와 대조할 수 있습니다. `survey_areas`는 추가 실측을 할 시설팀 문서의 구간이며, 지도 경로 계산은 검증된 형상과 통행 정보를 사용합니다. 출입 제한이 있는 통로는 이용 조건을 표시합니다.

챗봇에서 `건물 연결통로 전체`, `혜화관에서 법학관 가는 길`, `신공학관 9층 출입구`, `학교 현장조사 후보`를 입력해 볼 수 있습니다. `GET /campus/indoor-access`에서 출처가 포함된 전체 기록을 조회합니다. `tools/enrich_campus_intel.py`를 API 조회 옵션 없이 실행하면 기존 외부 API 수집값을 재사용하며 학교 자료를 갱신합니다.


### 공개 보행망으로 교내 길찾기

`혜화관 4층에서 만해관 정각교로 가는 길`을 입력하면 정각교와 양쪽으로 연결된 보행선을 표시합니다. OSM의 실제 정각교 길과 만해관 쪽 접근로를 사용합니다. 만해관 연결층과 현장 개방 여부는 확인이 필요합니다.

`경영관에서 신공학관 교내길`처럼 교내 길을 우선 요청할 수 있습니다. 공개 보행망은 별도로 그려진 인도·보행로·계단을 사용합니다. 인도 속성이 붙은 차도 중심선도 제외합니다. 출입구가 보행망에 연결되지 않은 건물은 주변 보행로 사이의 경로로 표시합니다. 기숙사는 공개 보행망의 출발·도착지에서 제외하며, 명시적으로 제한된 보행로도 탐색에서 제외합니다.

`data/campus_osm.json`은 2026-11-30에 [OpenStreetMap](https://www.openstreetmap.org/copyright)에서 내려받은 동국대 주변 보행망 데이터입니다. © OpenStreetMap contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). 이 데이터는 교내 조사 기록 및 카카오 응답과 별도로 저장합니다.


### 제보된 건물 간 이동 경로

`학술관에서 상록원 식당에 밥 먹으러 가고 싶어`를 입력하면 상록원 학생식당 2층과 주변 조사 기록을 안내합니다. 현재 공개 보행망에는 두 장소를 잇는 연속 보행선이 없습니다. 제보한 남쪽 동선은 비교용 참고선으로 열 수 있습니다. 1층 식당이나 3층 교직원식당을 지정하면 해당 목적지를 유지합니다.

`data/campus_building_routes.json`에는 사용자의 원본 제보선, 두 구름다리, 항공뷰·공개 보행망에서 얻은 남쪽 접근 참고선과 상록원 서쪽 도로변 임시 도착점, 층별 시설, 학교 자료의 실내 연결 참고를 기록합니다. 제보선은 현장 실측 거리나 무계단 경로로 사용하지 않습니다. 건물 위치와 보행선 시작·종료점이 떨어진 경우 지도와 결과에 구분해 표시합니다.

### AI 교내 경로 추천

로컬 `.env`에 `OPENAI_API_KEY`를 넣으면 챗봇이 질문과 현재 층, 학교 연결 자료, 항공뷰 제보, 교내 공개 보행망과 현장 검증 동선를 함께 비교합니다. 모델은 `OPENAI_MODEL`로 변경할 수 있으며 기본값은 `gpt-5.4-mini`입니다. 모델 호출에는 사용자의 질문과 추천에 필요한 후보 정보가 전달됩니다.

`경영관에서 학술관까지 비 피해서 실내 위주로 갈래`처럼 조건을 붙이거나, 경로 조회 뒤 `비 안 맞는 길로 다시 알려줘`처럼 이어서 질문할 수 있습니다. 학교 자료의 통로를 연결한 참고 후보는 확인된 층과 미확인 내부 이동을 표시합니다. AI가 고른 후보와 인용 근거는 서버에서 검사합니다. 보행선이 있는 후보만 지도에 표시하며, 무계단 조건을 확인할 수 없다면 AI 추천을 유보합니다. 키가 없거나 API 오류가 나면 기존 경로 조회를 계속 사용할 수 있습니다.
