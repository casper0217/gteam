# 동국길잡이 개발 시작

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

## 3. 다음 단계

1. 명진관·본관 자료 대조 완료 (2026-11-30).
2. 시설 조회 API와 목록 화면을 구현합니다.
3. 현장에서 확인한 보행 연결만 실제 그래프에 등록합니다.
4. 자연어 의도 분류와 후보 선택 후 대화를 연결합니다.
5. Leaflet 지도와 검수된 경로 형상을 표시합니다.

테스트용 A/B/C의 거리와 엣지는 가상 값이며 동국대학교 실제 경로가 아닙니다.

## 공식 캠퍼스맵 갱신

프로젝트 루트에서 다음 명령을 실행하면 학교 홈페이지가 현재 목록에 표시하는 건물·장소와 편의시설의 상세 카드를 다시 읽습니다.

```powershell
.\.venv\Scripts\python.exe tools\sync_campus_map.py
```

수집 결과는 `data/campus_map_snapshot.json`에 저장됩니다. 각 카드에는 학교 ID, 표시 번호, 분류, 좌표, 상세 안내, 사진 링크, 출처 URL이 있습니다. 층·운영시간 등은 학교가 기재한 카드 본문에서 확인할 수 있습니다. 목록 건수와 상세 응답의 ID가 일치하고 모든 카드를 읽은 뒤 파일을 교체합니다. 시설 검색용으로 검수한 항목은 `data/buildings.json`에서 관리합니다.

## 시설 검색 실행

```powershell
cd C:\gteam
.\.venv\Scripts\python.exe -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port 8000
```

브라우저에서 http://127.0.0.1:8000 을 엽니다. 출력을 검색하면 검수한 시설 위치와 학교 캠퍼스맵 카드를 볼 수 있습니다. 건물 필터는 층별 자료를 정리한 명진관과 본관에 적용됩니다.

### 채팅과 카카오맵

채팅에서는 시설 이름과 등록된 검색 표현을 문장에서 찾아 위치를 안내합니다. 내장 지도는 Kakao Developers의 JavaScript 키 설정에서 `http://127.0.0.1:8000`을 JavaScript SDK 도메인에 추가하고, `C:\gteam\.env`에 `KAKAO_JAVASCRIPT_KEY`를 넣은 뒤 아래와 같이 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port 8000 --env-file .env
```

학교 카드의 좌표는 시설 핀을, 검수한 층별 결과의 좌표는 건물 핀을 표시합니다.

## 다른 PC에서 실행

Git과 uv가 설치된 Windows에서 저장소 폴더를 열고 실행합니다.

```powershell
git pull --ff-only
Get-Item .\run-local.ps1
uv sync --locked --python 3.12
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

지도에는 카카오 JavaScript 키, 보행 경로 조회에는 카카오 REST 키를 사용합니다. 키는 개인의 .env에 입력합니다. JavaScript 키 설정에서 http://127.0.0.1:8000 을 SDK 도메인으로 등록합니다.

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

챗봇에서 `문화관 3층에서 경영관 2층 가는 길`이라고 입력합니다. 지도에는 선택된 보행 경로 한 개가 파란색으로 표시됩니다. 카카오 도보 API가 반환한 도로·보행로를 따라가며, 경로 조회에 실패하면 건물 위치를 표시합니다. 학교 자료에 위치가 확인되지 않은 구름다리는 챗봇에서 연결층을 안내합니다.

조사된 연결 통로를 길찾기에 쓰려면 `data/indoor_access.json`의 해당 연결에 `verification: "verified"`, `currently_open: true`, 측정한 `distance_m`, 양쪽 통로 입구를 잇는 GeoJSON `LineString`을 기록합니다. 출발·도착 층이 일치하고 보행 모드 조건에 맞는 경우 야외 경로와 비교합니다.

검증된 교내 동선에 도로가 포함되면 `data/campus_graph.json`의 도로 엣지에 `road_points`를 기록합니다. 좌표는 `[경도, 위도]` 순서이며 출발 접점, 최대 5개 보행 경유점, 도착 접점 순으로 저장합니다. 카카오가 반환한 도로 형상이 승인된 교내 동선과 이어질 때 하나의 경로에 포함합니다. 사전 그래프 탐색에는 엣지의 `distance_m`을 쓰고 최종 경로에는 카카오가 반환한 도로 거리를 반영합니다.


### 공개자료 기반 캠퍼스 이동 안내

`data/indoor_access.json`의 `connections`에는 건물 쌍과 확인된 층, `elevators`에는 승강기 안내, `documented_walks`에는 학교가 설명한 보행 동선을 저장합니다. 각 기록의 `source_refs`를 `sources`의 공식 자료와 대조할 수 있습니다. `survey_areas`는 추가 실측을 할 시설팀 문서의 구간이며, 지도 경로 계산은 검증된 형상과 통행 정보를 사용합니다. 출입 제한이 있는 통로는 이용 조건을 표시합니다.

챗봇에서 `건물 연결통로 전체`, `혜화관에서 법학관 가는 길`, `신공학관 9층 출입구`, `학교 현장조사 후보`를 입력해 볼 수 있습니다. `GET /campus/indoor-access`에서 출처가 포함된 전체 기록을 조회합니다. `tools/enrich_campus_intel.py`를 API 조회 옵션 없이 실행하면 기존 외부 API 수집값을 재사용하며 학교 자료를 갱신합니다.


### 공개 보행망으로 교내 길찾기

`혜화관 4층에서 만해관 정각교로 가는 길`을 입력하면 정각교와 양쪽으로 연결된 보행선을 표시합니다. OSM의 실제 정각교 길과 만해관 쪽 접근로를 사용합니다. 만해관 연결층과 현장 개방 여부는 확인이 필요합니다.

`경영관에서 신공학관 교내길`처럼 교내 길을 우선 요청할 수 있습니다. 카카오와 교내 보행망에서 모두 경로를 찾으면 경로 버튼으로 보행선을 전환합니다. 출입구가 보행망에 연결되지 않은 건물은 주변 보행로 사이의 경로로 표시합니다. 기숙사는 공개 보행망의 출발·도착지에서 제외하며, 명시적으로 제한된 보행로도 탐색에서 제외합니다.

`data/campus_osm.json`은 2026-11-30에 [OpenStreetMap](https://www.openstreetmap.org/copyright)에서 내려받은 동국대 주변 보행망 데이터입니다. © OpenStreetMap contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). 이 데이터는 교내 조사 기록 및 카카오 응답과 별도로 저장합니다.


### 제보된 건물 간 이동 경로

`학술관에서 상록원 식당에 밥 먹으러 가고 싶어`를 입력하면 학술관 11번 핀 부근에서 시작하는 남쪽 교내 동선을 우선 표시하고, 상록원 학생식당 2층을 안내합니다. 1층 식당이나 3층 교직원식당을 지정하면 해당 목적지를 유지합니다.

`data/campus_building_routes.json`에는 첨부 항공뷰 표시를 캠퍼스 핀에 맞춰 보정한 참고선, 층별 시설, 학교 자료의 실내 연결 참고를 기록합니다. 제보선은 현장 실측 거리나 무계단 경로로 사용하지 않습니다. 외부 API가 건물 위치에서 떨어진 도로점을 반환하면 지도와 결과에 건물 위치와 보행선 시작·종료점을 구분합니다.

### AI 교내 경로 추천

로컬 `.env`에 `OPENAI_API_KEY`를 넣으면 챗봇이 질문과 현재 층, 학교 연결 자료, 항공뷰 제보, 교내 공개 보행망 및 외부 조회 후보를 함께 비교합니다. 모델은 `OPENAI_MODEL`로 변경할 수 있으며 기본값은 `gpt-5.4-mini`입니다. 모델 호출에는 사용자의 질문과 추천에 필요한 후보 정보가 전달됩니다.

`경영관에서 학술관까지 비 피해서 실내 위주로 갈래`처럼 조건을 붙이거나, 경로 조회 뒤 `비 안 맞는 길로 다시 알려줘`처럼 이어서 질문할 수 있습니다. 학교 자료의 통로를 연결한 참고 후보는 확인된 층과 미확인 내부 이동을 표시합니다. AI가 고른 후보와 인용 근거는 서버에서 검사합니다. 보행선이 있는 후보만 지도에 표시하며, 무계단 조건을 확인할 수 없다면 AI 추천을 유보합니다. 키가 없거나 API 오류가 나면 기존 경로 조회를 계속 사용할 수 있습니다.
