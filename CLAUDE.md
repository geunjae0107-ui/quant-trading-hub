# 프로젝트 안내 (Claude용)

국내·미국 주식과 코인을 분석해 보여 주는 **개인용 Streamlit 대시보드**입니다. 주문 기능은 없고, 판단을 돕는 화면과 텔레그램 알림만 있습니다.

## 반드시 지킬 규칙

1. **한국어로 쉽게 설명한다.** 전문 용어를 쓰면 짧게 뜻을 덧붙인다.
2. **비밀번호, 토큰, API 키는 묻지도 저장하지도 않는다.** 코드, 문서, 로그, 커밋 어디에도 남기지 않는다.
3. **바닥 확인 후 중장기 분할 매수 로직과 가치 점수는 사용자 허락 없이 바꾸지 않는다.** 대상은 아래 "보호 구역"에 있다.
4. **GitHub에 올리기(push, PR) 전에 반드시 사용자에게 확인받는다.** 무엇이 바뀌는지 먼저 쉽게 설명한다.

### 보호 구역 (허락 없이 수정 금지)

`app.py` 안의 `_LT_SRC` 문자열에 들어 있는 장기 투자 엔진과 그 화면입니다.

| 내용 | 위치 (이름으로 검색) |
|---|---|
| 가치 점수의 가중치·등급 기준·업종별 기준 | `DEFAULT_CFG` |
| 가치 점수 계산과 등급 상한 | `compute`, `roe_band`, `_scores`, `safety_caps`, `_total`, `_grade`, `evaluate` |
| 바닥 단계 판정과 흔적 7개 | `STAGE`, `VOL_CHECKS`, `BREAK_VOL`, `analyze_tf` |
| 분할 매수 유효 판정과 1·2·3차 가격 구간 (30/30/40%) | `bottom_analysis` |
| 가치 점수 화면의 분할 매수 계획 (30/35/35%) | `plan`, `DEFAULT_CFG["plan"]`, `_lt_plan` |

`longterm_config.json`을 만들면 `DEFAULT_CFG` 값이 덮어써지므로, 이 파일을 만들거나 고치는 것도 허락이 필요하다.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `app.py` | 앱 전체 (9,000줄 이상) |
| `requirements.txt` | 필요한 패키지 (버전 고정 없음) |
| `alerts/lt_alert.py` | 중·장기 알림 (보유 종목 + 새 분할 매수 타점). GitHub Actions가 실행 |
| `alerts/dart_check.py` | 알림에 붙는 국내 공시 점검 (DART, 표시 전용). 요청 주소에 키가 들어가므로 통신 오류 원문을 출력하지 않음 |
| `alerts/news_check.py` | 알림 뒤에 따로 보내는 뉴스 점검 (제미나이 + Google 검색, 표시 전용). 모델은 `MODEL`에서만 바꿈. 회사 이름과 티커만 보내고 하루 최대 15회 호출 |
| `alerts/telegram_alert.py` | 예전 스윙 알림. `lt_alert.py`가 엔진 불러오기와 전송 기능을 가져다 쓰므로 지우지 않음 |
| `alerts/alert_run.bat` | 예전 스윙 알림을 PC에서 실행 |
| `.github/workflows/telegram_alert.yml` | 월~토 아침 06:37(KST) 중·장기 알림 (월요일은 주간 요약). 토큰, 보유 종목(`HOLDINGS`), DART 키(`DART_API_KEY`), 제미나이 키(`GEMINI_API_KEY`)는 GitHub Secrets에서만 읽음 |
| `.streamlit/config.toml` | Streamlit 설정 |

## app.py 읽는 법

**전체를 읽지 않는다.** 줄 번호는 자주 바뀌므로 함수 이름으로 찾고 필요한 부분만 읽는다.

```
grep -nE '^(def|class) ' app.py
```

앞에서 뒤로 가는 순서:

| 부분 | 대표 함수 |
|---|---|
| 환율·VIX 등 거시 지표 | `get_krw_exchange_rate`, `get_vix` |
| 보조지표와 시장 국면 | `add_indicators`, `analyze_market_cycle` |
| 스윙 매매 신호와 매수 사다리 | `ict_analysis`, `ict_verdict`, `ict_ladder` |
| 시세 받기 | `load_crypto`, `load_yf_data` |
| 보유 종목 관리 | `position_plan` |
| 종목 목록 | `SCREEN_UNIVERSE`, `kospi200_list`, `sp500_list`, `full_universe` |
| 전 종목 스캔, 오늘의 매수 | `scan_market`, `render_today` |
| 사이드바와 화면 메뉴 | `NAV`, `SUBNAV`, `market_choice` |
| 시장 국면 | `rg_build`, `render_regime` |
| 장기 투자 엔진 (보호 구역) | `_LT_SRC`, `_lt_mod` |
| 장기 투자 화면, 바닥 흔적 찾기 | `render_longterm`, `_lt_bottom_rank`, `render_today_bottom` |
| 금리 | `fred_series`, `rate_state`, `render_rate` |
| 홈 | `render_home` |
| 선택한 메뉴 그리기 | 파일 끝의 `if market_choice == ...` |

### 고칠 때 조심할 점

- **저장소가 공개다.** 보유 종목·평단·수량·알림 내용이 파일, Actions 로그, 상태 파일에 남지 않게 한다. `lt_alert.py`의 `cli()`(로그 차단)와 `pack_state()`(암호 지문)를 유지한다.
- 장기 투자 엔진은 일반 코드가 아니라 **문자열(`_LT_SRC`) 안의 코드**다. 그래서 편집기나 문법 검사가 오류를 잡지 못한다.
- `# 사이드바 네비게이션` 구분선을 지우거나 바꾸면 안 된다. 텔레그램 알림이 이 줄 앞까지만 잘라서 실행한다.
- 같은 이름의 함수가 앱과 `_LT_SRC` 안에 따로 있을 수 있다 (예: `_num`).
- 데이터는 대부분 캐시(임시 저장)된다. 고친 결과가 안 보이면 캐시부터 의심한다.

## 데이터 출처

- 주식·지수·환율·재무: 야후 파이낸스 (`yfinance`)
- 코인: `ccxt`로 여러 거래소
- 코스피200 목록: 네이버 금융. 실패하면 앱 내장 목록(`KR_EMBED`, 2026-12-26 기준). 섹터는 항상 `KR_EMBED`에서 가져오므로, 새로 편입된 종목이 '기타'로 나오면 이 표에 추가한다
- S&P 500 목록: GitHub 공개 자료. 실패하면 앱 내장 목록
- 금리: FRED, 뉴욕 연준. 실패하면 대체 자료 (2026-12-26 확인: 이 PC에서 FRED 연결 실패, 뉴욕 연준은 정상)

실패해도 대체 자료로 조용히 넘어가는 곳이 많다. "화면이 나온다"와 "최신 자료를 받았다"를 구분해서 확인하고 보고한다.

## PC에서 실행 (Windows PowerShell)

```powershell
python -m venv .venv                                        # 처음 한 번만
.\.venv\Scripts\python -m pip install -r requirements.txt   # 처음 한 번만
.\.venv\Scripts\python -m streamlit run app.py --server.address 127.0.0.1
```

브라우저에서 `http://127.0.0.1:8501`을 연다. 끝낼 때는 실행한 창에서 `Ctrl+C`를 누른다.

자동 테스트는 아직 없다. 고친 뒤에는 앱을 실행해 관련 화면을 직접 확인한다.
