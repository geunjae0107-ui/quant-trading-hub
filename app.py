import streamlit as st
import ccxt
import yfinance as yf
import pandas as pd
import numpy as np
import math
import os
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import requests
from types import SimpleNamespace as NS

st.set_page_config(page_title="PRO 퀀트 트레이딩 대시보드", layout="wide", initial_sidebar_state="expanded")

# ==========================================
# 튜닝 상수 (실제 데이터로 검증하며 여기만 조정하세요)
# ==========================================
RANGE_N = 120              # 지역적 바닥/천장, 볼륨 프로파일, 피보나치 산정 기준 봉 수
PIV_K = 5                  # 피벗 확정 지연: 고점/저점 이후 K봉이 지나야 확정 (미래 참조 방지)
LONG_EMA = 100             # 장기 이평선 (is_crashed 판정용)
CRASH_DD = 0.20            # 범위 고점 대비 이 비율 이상 하락해야 '급락 이탈'로 인정
ACC_CAP_NO_TRIPLE = 55     # 진바닥 3박자 미충족 시 매집 점수 상한 (트리거 확정 전)
BEARFLAG_SLOPE = -2.0      # 역배열 급락 기준 (EMA50 기울기 / 평균 변동성)
BEARFLAG_PENALTY = 15      # 급락 중 횡보 신호가 나오면 매집 점수에서 삭감할 점수
MTF_VETO_RATIO = 1.0       # 상위 프레임 하락 시 매집 점수 삭감 비율 (1.0 = 완전 무효)
POC_BINS = 24              # 볼륨 프로파일 가격 구간 수
VA_PCT = 0.70              # 밸류 에어리어(거래량 누적 비율)

# --- SMC 구조 (Setup & Trigger) ---
CHOCH_BREAK_ATR = 0.3      # IBSL 위로 이 배수(ATR)만큼 종가가 올라서야 '강한 돌파'
CHOCH_SETTLE = 2           # 돌파봉 포함 이 횟수만큼 종가가 돌파선 위에 있어야 '안착'
CHOCH_WINDOW = 12          # 트리거 유효 기간(봉). 이후에는 일반 국면 점수로 판단
CHOCH_CTX_N = 60           # 이 기간 안에 하락 구조(고점 하락 LH)가 있었어야 반전(CHoCH)으로 인정
SETUP_MEM = 60             # 투매(셀링 클라이맥스) 흔적을 셋업 소진 신호로 기억하는 기간(봉)
SETUP_LOOKBACK = 20        # 돌파 직전 이 기간(봉) 안에 바닥 셋업이 성립했으면 '셋업 선행'으로 인정
DIV_MAX_AGE = 40           # 다이버전스·스윕으로 인정할 '마지막 저점 피벗'의 최대 경과 봉수
VOL_BASE_N = 60            # 거래량 기준선(중앙값) 계산 봉수
SSL_WICK_N = 6             # 꼬리로 직전 저점을 쓸어냈는지 확인할 봉수
CHOCH_EXT_ATR = 2.5        # 돌파선에서 이 배수(ATR) 이상 벌어지면 '추격' 경고
TRIGGER_BONUS_ACC = 30     # 트리거 확정 시 매집 가점 (셋업 선행 미확인이면 절반)
TRIGGER_BONUS_UP = 20      # 트리거 확정 시 상승 가점

# --- 매매 계획 (SL/TP, 손익비, 비중) ---
SL_ATR_MULT = 1.5          # 손절 = 진입가 - 1.5 ATR (또는 직전 저점 아래 중 가까운 쪽)
TP1_ATR_MULT = 2.0         # 1차(생존형) 익절 = 진입가 + 2.0 ATR
TP_ATR_MULT = 3.0          # 2차(구조적) 익절의 대체값 = 진입가 + 3.0 ATR (위쪽 저항이 없을 때)
TP3_TRAIL_ATR = 3.0        # 3차(추세 추종) 트레일링 스탑 = 진입 후 고점 - 3.0 ATR
TP_WEIGHTS = (0.4, 0.4, 0.2)   # 기대 손익비(rr_blend) 추정용 가중치 — 화면의 청산 안내는 '1차 50% + 잔여 트레일링' 2단계
HIST_BARS = 60             # '과거 국면 표시'에서 다시 판정할 최근 봉 수 (연산량 제한)
MIN_RISK_ATR = 0.8         # 손절폭 최소값 (너무 타이트한 손절 방지)
RES_MIN_GAP_ATR = 1.0      # 다음 저항으로 인정할 최소 거리 (ATR 배수)
RR_MIN = 1.5               # 이 손익비 미만이면 진입 부적합
RISK_PER_TRADE = 2.0       # 1회 매매 허용 손실 (총자산 대비 %) — 사이드바에서 바꿈
MAX_POSITION_PCT = 30.0    # 단일 종목 최대 비중 (총자산 대비 %) — 손실 % 기준 모드에서만 적용
SIZE_MODE = "v11"          # "v11" = 1차에 한 번에 · 수량 = 총자산 × 1회 손실 % ÷ 1주 손실 (v1.1 매매 규칙) · 예전 방식: "shares"(차수마다 N주), "risk"(30/30/40)
SHARES_PER_TRANCHE = (1, 1, 1)   # 주 단위 모드: 1차(발목) · 2차 · 3차(무릎)에 살 주식 수
OPEN_CAP_PCT = 3.0         # 주문 방식(갭 분석 2026-11-12): 신호 다음 날 시가 매수, 상한 = 신호 종가 +3% (지정가 대기보다 신호당 +0.067R)

# 한 단계 상위 프레임과, 그 프레임의 봉 하나가 '완성'되는 데 걸리는 시간
UPPER_TF = {"15분": "1시간", "1시간": "4시간", "4시간": "1일", "1일": "주봉", "주봉": "월봉", "월봉": None}
HTF_DELTA = {"1시간": pd.Timedelta(hours=1), "4시간": pd.Timedelta(hours=4), "1일": pd.Timedelta(days=1),
             "주봉": pd.Timedelta(days=7), "월봉": pd.Timedelta(days=31)}

# ==========================================
# 외부 API (모든 호출은 실패해도 앱이 멈추지 않도록 예외 처리)
# ==========================================
def _http_json(url, timeout=5):
    """JSON GET. 실패/지연/비정상 응답이면 None 반환 (예외를 밖으로 내보내지 않음)"""
    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None

@st.cache_data(ttl=3600)
def get_krw_exchange_rate():
    """USD/KRW 환율. (환율, 출처) 반환. yfinance → open.er-api → 고정값 순으로 시도."""
    try:
        h = yf.Ticker("KRW=X").history(period="5d", timeout=8)
        v = float(h['Close'].dropna().iloc[-1])
        if v > 0:
            return v, "yfinance"
    except Exception:
        pass
    try:
        j = _http_json("https://open.er-api.com/v6/latest/USD", timeout=5)
        v = float(j['rates']['KRW'])
        if v > 0:
            return v, "open.er-api"
    except Exception:
        pass
    return 1350.0, "고정값 (외부 환율 조회 실패)"

KRW_RATE, KRW_SRC = get_krw_exchange_rate()

@st.cache_data(ttl=600)
def get_btc_dominance():
    """BTC 도미넌스(%). 실패 시 None (가짜 기본값을 쓰지 않음)."""
    try:
        j = _http_json('https://api.coingecko.com/api/v3/global', timeout=5)
        v = float(j['data']['market_cap_percentage']['btc'])
        return v if v > 0 else None
    except Exception:
        return None

@st.cache_data(ttl=900)
def get_fear_greed():
    """Alternative.me 공포·탐욕 지수. {'value': int, 'label': str} 또는 None."""
    try:
        j = _http_json('https://api.alternative.me/fng/?limit=1', timeout=5)
        row = j['data'][0]
        return {"value": int(row['value']), "label": str(row.get('value_classification', ''))}
    except Exception:
        return None

def _yf_last_two(ticker):
    """yfinance 최근 종가와 직전 종가. 실패하면 예외를 그대로 올림 (호출하는 쪽에서 N/A 처리)"""
    h = yf.Ticker(ticker).history(period="10d", timeout=8)
    s = h['Close'].dropna()
    if s.empty:
        raise ValueError(f"{ticker}: 빈 데이터")
    last = float(s.iloc[-1])
    prev = float(s.iloc[-2]) if len(s) >= 2 else None
    return last, prev

@st.cache_data(ttl=600)
def get_vix():
    """CBOE 변동성 지수(^VIX). (값, 전일 대비 변화) 반환, 실패 시 ("N/A", None)"""
    try:
        last, prev = _yf_last_two("^VIX")
        return last, (last - prev if prev is not None else None)
    except Exception:
        return "N/A", None

@st.cache_data(ttl=600)
def get_us10y():
    """미국 10년물 국채 금리(^TNX, %). (값, 전일 대비 %p 변화) 반환, 실패 시 ("N/A", None)"""
    try:
        last, prev = _yf_last_two("^TNX")
        if last > 20:                      # 과거 야후 표기(금리 x10)로 들어오는 경우 보정
            last, prev = last / 10, (prev / 10 if prev is not None else None)
        return last, (last - prev if prev is not None else None)
    except Exception:
        return "N/A", None

@st.cache_data(ttl=600)
def get_dxy():
    """달러 인덱스(DX-Y.NYB). (값, 전일 대비 변화) 반환, 실패 시 ("N/A", None)"""
    try:
        last, prev = _yf_last_two("DX-Y.NYB")
        return last, (last - prev if prev is not None else None)
    except Exception:
        return "N/A", None

def _macro_metric(label, data, fmt, delta_fmt, delta_color="normal"):
    """(값, 변화) 튜플을 사이드바 metric으로 출력. 값이 "N/A"면 그대로 표시"""
    val, chg = data
    if val == "N/A" or val is None:
        st.sidebar.metric(label, "N/A")
    else:
        st.sidebar.metric(label, fmt.format(val),
                          delta_fmt.format(chg) if chg is not None else None, delta_color=delta_color)

@st.cache_data(ttl=600)
def get_sector_volumes(sectors_dict):
    all_tickers = [t.split(" ")[0] for ticks in sectors_dict.values() for t in ticks]
    try:
        df = yf.download(all_tickers, period="5d", auto_adjust=True, progress=False, timeout=10)
        is_multi = isinstance(df.columns, pd.MultiIndex)
        vols = {}
        for sec, ticks in sectors_dict.items():
            sec_vol = 0
            for tick_str in ticks:
                tick = tick_str.split(" ")[0]
                try:
                    if is_multi:
                        close = df['Close'][tick].dropna().iloc[-1]
                        vol = df['Volume'][tick].dropna().iloc[-1]
                    else:
                        close = df['Close'].dropna().iloc[-1]
                        vol = df['Volume'].dropna().iloc[-1]
                    sec_vol += float(close * vol)
                except Exception:
                    pass
            vols[sec] = sec_vol
        return vols
    except Exception:
        return {s: 0 for s in sectors_dict.keys()}

# ==========================================
# 지표 계산 (모든 지표는 '해당 봉까지의 데이터'만 사용 → 미래 참조 없음)
# ==========================================
def add_indicators(df):
    """모든 지표를 pandas로 직접 계산 (2026-12-20: 관리가 끊긴 pandas_ta 의존성 제거 — 최신 numpy·pandas에서 설치 오류가 잦음).
    EMA_20 · EMA_50은 pandas_ta와 같은 방식(첫 값 = 단순평균, adjust=False)으로 계산해 결과가 같음"""
    for n in (20, 50):
        c0 = df['close'].astype(float).copy()
        if len(c0) >= n:
            seed = c0.iloc[:n].mean()
            c0.iloc[:n - 1] = np.nan
            c0.iloc[n - 1] = seed
        df[f'EMA_{n}'] = c0.ewm(span=n, adjust=False).mean()
    c, h, l, v = df['close'], df['high'], df['low'], df['volume']
    df['EMA_100'] = c.ewm(span=LONG_EMA, adjust=False, min_periods=LONG_EMA).mean()

    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr14 = tr.rolling(14).mean()
    df['ATR_ABS'] = atr14
    df['ATR_PCT'] = atr14 / c
    df['OBV'] = (np.sign(c.diff()).fillna(0) * v).cumsum()

    # RSI (Wilder 14)
    diff = c.diff()
    avg_g = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    avg_l = (-diff).clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rs = avg_g / avg_l.replace(0, np.nan)
    df['RSI'] = (100 - 100 / (1 + rs)).where(avg_l != 0, 100.0)

    # MACD 히스토그램 (12, 26, 9)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False, min_periods=26).mean()
    df['MACD_HIST'] = macd - macd.ewm(span=9, adjust=False).mean()

    # 볼린저 밴드(20, 2σ) 폭 + 켈트너 채널(EMA20 ± 1.5×ATR20) 스퀴즈
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std(ddof=0)
    bb_up, bb_lo = mid + 2 * sd, mid - 2 * sd
    df['BB_MID'] = mid
    df['BBW'] = (bb_up - bb_lo) / mid
    atr20 = tr.rolling(20).mean()
    kc_mid = c.ewm(span=20, adjust=False).mean()
    df['SQUEEZE'] = (bb_up < kc_mid + 1.5 * atr20) & (bb_lo > kc_mid - 1.5 * atr20)

    # 후행성 피벗: (t-K)봉이 t-2K ~ t 구간의 최고/최저면 t 시점에 확정. center=True 미사용.
    K, W = PIV_K, 2 * PIV_K + 1
    is_ph = h.shift(K) == h.rolling(W).max()
    is_pl = l.shift(K) == l.rolling(W).min()
    # 인접한 봉의 고가/저가가 같으면 같은 피벗이 중복 확정되므로, 연속된 동일 값은 첫 번째만 남김
    is_ph = is_ph & ~(is_ph.shift(1, fill_value=False) & (h.shift(K) == h.shift(K + 1)))
    is_pl = is_pl & ~(is_pl.shift(1, fill_value=False) & (l.shift(K) == l.shift(K + 1)))
    df['PIV_H'] = h.shift(K).where(is_ph)
    df['PIV_H_RSI'] = df['RSI'].shift(K).where(is_ph)
    df['PIV_H_MACD'] = df['MACD_HIST'].shift(K).where(is_ph)
    df['PIV_L'] = l.shift(K).where(is_pl)
    df['PIV_L_RSI'] = df['RSI'].shift(K).where(is_pl)
    df['PIV_L_MACD'] = df['MACD_HIST'].shift(K).where(is_pl)

    # SMC 구조: 확정된 최근 피벗 (IBSL = 직전 반등 고점, ISSL = 직전 저점). 모두 ffill이라 미래 참조 없음.
    df['IBSL'] = df['PIV_H'].ffill()
    df['ISSL'] = df['PIV_L'].ffill()
    dh = df['PIV_H'].dropna().diff()
    dl = df['PIV_L'].dropna().diff()
    df['LH_STATE'] = ((dh < 0).astype(float).reindex(df.index).ffill().fillna(0.0) > 0.5)   # 최근 고점이 낮아지는 중(하락 구조)
    df['HL_STATE'] = ((dl > 0).astype(float).reindex(df.index).ffill().fillna(0.0) > 0.5)   # 최근 저점이 높아지는 중

    # Bullish CHoCH 이벤트: 하락 구조(LH) 상태에서, 종가가 '직전 시점의' IBSL을 ATR 0.3배 이상 강하게 상향 돌파
    # 횡보 바닥 안의 잔파동(미세한 HH)이 하락 구조를 지워버리지 않도록, 최근 CHOCH_CTX_N봉 안에 하락 구조(LH)가 있었으면 인정
    down_mem = df['LH_STATE'].astype(float).rolling(CHOCH_CTX_N, min_periods=1).max() > 0.5
    lvl = df['IBSL'].shift(1)
    strong = c > lvl + CHOCH_BREAK_ATR * atr14
    df['BULL_CHOCH'] = strong & ~strong.shift(1, fill_value=False) & down_mem.shift(1, fill_value=False)
    df['BRK_LVL'] = lvl.where(df['BULL_CHOCH'])

    # ==========================================
    # Phase 1 셋업 조건: 모든 봉에 대해 한 번에 벡터 연산 (봉마다 루프를 돌지 않음)
    # rolling/shift만 쓰므로 각 봉은 '그 봉까지의 데이터'만 참조합니다 (미래 참조 없음).
    # ==========================================
    hi_r = h.rolling(RANGE_N, min_periods=20).max()
    lo_r = l.rolling(RANGE_N, min_periods=20).min()
    rng_r = (hi_r - lo_r).replace(0, np.nan)
    df['POS_R'] = (c - lo_r) / rng_r          # 범위 내 위치 (0 = 바닥, 1 = 천장)
    dd_r = 1 - c / hi_r                       # 범위 고점 대비 낙폭

    # (1) 장기선 이탈: 장기 EMA 아래 + 고점 대비 CRASH_DD 이상 하락
    df['CRASHED'] = (c < df['EMA_100']) & (dd_r >= CRASH_DD)

    # (2) 변동성 수축: 스퀴즈 중이거나, ATR이 중앙값 대비 줄고 밴드폭이 하위권
    atr_med_r = df['ATR_PCT'].rolling(200, min_periods=20).median()
    comp_r = (df['ATR_PCT'] / atr_med_r) < 0.85
    bbw_pct_r = df['BBW'].rolling(RANGE_N, min_periods=20).rank(pct=True)
    df['CONSOLIDATING'] = df['SQUEEZE'] | (comp_r & (bbw_pct_r <= 0.35))

    # 직전 두 개의 '확정 저점 피벗'을 각 봉 시점 기준으로 나란히 정렬 (값·RSI·MACD·경과 봉수)
    mask_l = df['PIV_L'].notna()
    def _pair(col):
        s = df[col].where(mask_l)
        return s.ffill(), s[mask_l].shift(1).reindex(df.index).ffill()
    pl_last, pl_prev = _pair('PIV_L')
    plr_last, plr_prev = _pair('PIV_L_RSI')
    plm_last, plm_prev = _pair('PIV_L_MACD')
    idx_s = pd.Series(np.arange(len(df)), index=df.index, dtype=float)
    age_last = idx_s - idx_s.where(mask_l).ffill()
    age_prev = idx_s - idx_s[mask_l].shift(1).reindex(df.index).ffill()
    fresh_l = (age_last <= DIV_MAX_AGE) & (age_prev <= RANGE_N)
    lower_low = pl_last < pl_prev

    # (3) 소진 신호: 투매 흔적 / OBV 강세 / RSI·MACD 강세 다이버전스
    vol_base_r = v.rolling(VOL_BASE_N, min_periods=10).median().replace(0, np.nan)
    climax_bar = (v > 2.5 * vol_base_r) & (c < df['open']) & (((l - lo_r) / rng_r) < 0.25)
    sell_climax_mem = climax_bar.astype(float).rolling(SETUP_MEM, min_periods=1).max() > 0
    pr20 = c / c.shift(20) - 1
    obv_chg = df['OBV'] - df['OBV'].shift(20)
    df['BULL_OBV'] = ((obv_chg.abs() > vol_base_r * 2) & (df['POS_R'] <= 0.45)
                      & (pr20 <= 0.01) & (obv_chg > 0))
    df['BULL_DIV_RSI'] = lower_low & (plr_last > plr_prev + 1.0) & fresh_l & (df['POS_R'] <= 0.5)
    df['BULL_DIV_MACD'] = lower_low & (plm_last > plm_prev) & fresh_l & (df['POS_R'] <= 0.5)
    df['EXHAUSTION'] = sell_climax_mem | df['BULL_OBV'] | df['BULL_DIV_RSI'] | df['BULL_DIV_MACD']

    # (4) SSL 유동성 스윕: 직전 저점을 아래로 쓸어낸 뒤 그 위로 회복 (셋업 보조 항목)
    conf_sweep_r = lower_low & (c > pl_prev) & fresh_l
    wick_sweep_r = (l.rolling(SSL_WICK_N, min_periods=1).min() < df['ISSL']) & (c > df['ISSL'])
    df['SSL_SWEEP'] = conf_sweep_r | wick_sweep_r

    # 셋업 성립(B급) = 장기선 이탈 + 변동성 수축 + 소진 신호
    df['SETUP_OK'] = df['CRASHED'] & df['CONSOLIDATING'] & df['EXHAUSTION']
    # 3중 교차 검증(A급) = 위 조건 + ① SSL 유동성 스윕 + ② 모멘텀 다이버전스 동반
    df['SETUP_DIV'] = df['BULL_DIV_RSI'] | df['BULL_DIV_MACD']
    df['SETUP_A'] = df['SETUP_OK'] & df['SSL_SWEEP'] & df['SETUP_DIV']
    # 차트 매수 마커용: 돌파봉이 마감 확정된 다음 봉에 True (실제로 행동 가능해진 시점)
    df['BULL_CHOCH_CONFIRMED'] = df['BULL_CHOCH'].shift(1, fill_value=False).astype(bool)
    return df

# ==========================================
# 시장 국면 엔진: 매집 → 상승 → 분배 → 하락
# ==========================================
# 세력의 의도를 직접 알 수는 없으므로, 가격·거래량에 남는 흔적으로 국면을 추정합니다.
# 점수판(4개 영역 25점씩) + 가짜 바닥 방어 보정 + SMC 2단계 진입(셋업 → 트리거) 게이트로 구성됩니다.
PHASE_ORDER = ["하락", "분배", "매집", "상승"]  # 동점이면 앞쪽(보수적)을 우선
PHASE_META = {
    "매집": {"icon": "🔵", "color": "#2196f3"},
    "상승": {"icon": "🟢", "color": "#26a69a"},
    "분배": {"icon": "🟣", "color": "#ab47bc"},
    "하락": {"icon": "🔴", "color": "#ef5350"},
}

def _val(df, col, idx=-1, default=None):
    try:
        v = df[col].iloc[idx]
        return default if pd.isna(v) else float(v)
    except Exception:
        return default

def _flag(d, col, idx=-1):
    """미리 계산된 boolean 컬럼을 안전하게 읽기 (컬럼 없음/NaN이면 False)"""
    try:
        v = d[col].iloc[idx]
        return False if pd.isna(v) else bool(v)
    except Exception:
        return False

def _fmt_price(x):
    if x is None: return "N/A"
    if x >= 1000: return f"{x:,.0f}"
    if x >= 1: return f"{x:,.2f}"
    return f"{x:.6g}"

def _naive(ts):
    """시간 열을 tz 없는 UTC 시각으로 통일 (상·하위 프레임 비교용)"""
    ts = pd.to_datetime(ts)
    if getattr(ts.dt, 'tz', None) is not None:
        ts = ts.dt.tz_convert('UTC').dt.tz_localize(None)
    return ts

def _trail_true(arr):
    cnt = 0
    for x in arr[::-1]:
        if x: cnt += 1
        else: break
    return cnt

def _pivot_idx(d, col, within=RANGE_N):
    if col not in d.columns:
        return np.array([], dtype=int)
    arr = d[col].to_numpy(dtype=float)
    idx = np.flatnonzero(~np.isnan(arr))
    return idx[idx >= len(d) - within]

def _divergence(d, side, within=RANGE_N, max_age=DIV_MAX_AGE):
    """약세(side='H') 다이버전스 판정용. 강세(side='L')는 add_indicators의 BULL_DIV_* 컬럼을 사용합니다."""
    col = 'PIV_L' if side == 'L' else 'PIV_H'
    if col + '_RSI' not in d.columns or col + '_MACD' not in d.columns:
        return {"rsi": False, "macd": False}
    idx = _pivot_idx(d, col, within)
    if len(idx) < 2:
        return {"rsi": False, "macd": False}
    a, b = idx[-2], idx[-1]
    px = d[col].to_numpy(dtype=float)
    rsi = d[col + '_RSI'].to_numpy(dtype=float)
    mac = d[col + '_MACD'].to_numpy(dtype=float)
    fresh = (len(d) - 1 - b) <= max_age
    if side == 'L':
        price_ok = px[b] < px[a]
        rsi_ok = not (np.isnan(rsi[a]) or np.isnan(rsi[b])) and rsi[b] > rsi[a] + 1.0
        mac_ok = not (np.isnan(mac[a]) or np.isnan(mac[b])) and mac[b] > mac[a]
    else:
        price_ok = px[b] > px[a]
        rsi_ok = not (np.isnan(rsi[a]) or np.isnan(rsi[b])) and rsi[b] < rsi[a] - 1.0
        mac_ok = not (np.isnan(mac[a]) or np.isnan(mac[b])) and mac[b] < mac[a]
    return {"rsi": bool(price_ok and rsi_ok and fresh), "macd": bool(price_ok and mac_ok and fresh)}

def _volume_profile(w, bins=POC_BINS, va=VA_PCT):
    """최근 구간의 가격대별 거래량(VPVR 근사: 봉의 전형가 hlc3에 거래량 배분) → POC, 밸류 에어리어(VAL~VAH)"""
    lo, hi = float(w['low'].min()), float(w['high'].max())
    if not hi > lo:
        return None
    tp = ((w['high'] + w['low'] + w['close']) / 3).to_numpy(dtype=float)
    vv = w['volume'].to_numpy(dtype=float)
    ok = ~(np.isnan(tp) | np.isnan(vv))
    hist, edges = np.histogram(tp[ok], bins=bins, range=(lo, hi), weights=vv[ok])
    total = float(hist.sum())
    if total <= 0:
        return None
    k = int(hist.argmax())
    a = b = k
    acc = float(hist[k])
    while acc < va * total and (a > 0 or b < bins - 1):
        up = hist[b + 1] if b < bins - 1 else -1.0
        dn = hist[a - 1] if a > 0 else -1.0
        if up >= dn:
            b += 1
            acc += float(hist[b])
        else:
            a -= 1
            acc += float(hist[a])
    centers = (edges[:-1] + edges[1:]) / 2
    return {"poc": float(centers[k]), "val": float(edges[a]), "vah": float(edges[b + 1]),
            "hist": hist, "centers": centers, "total": total}

def _poc_state(w, price, poc, tol):
    if poc is None:
        return "none"
    r = w.tail(10)
    if price >= poc:
        return "support" if float(r['low'].min()) <= poc + tol else "above"
    return "resist" if float(r['high'].max()) >= poc - tol else "below"

def htf_regime(hsub, label):
    """상위 프레임 거시 추세: 장기 EMA(기본 200) 기준 bull / bear / neutral. 데이터가 짧으면 근사 EMA 사용."""
    n = len(hsub)
    if n < 60:
        return {"state": "n/a", "label": label, "span": 0, "approx": False}
    c = hsub['close']
    span = 200 if n >= 220 else max(50, n // 2)
    e = c.ewm(span=span, adjust=False).mean()
    atr_med = 0.02
    if 'ATR_PCT' in hsub.columns:
        m = hsub['ATR_PCT'].dropna().median()
        atr_med = float(m) if not pd.isna(m) else 0.02
    atr_med = max(atr_med, 1e-4)
    slope = (float(e.iloc[-1]) / float(e.iloc[-11]) - 1) / atr_med
    price = float(c.iloc[-1])
    if price < e.iloc[-1] and slope < -0.5:
        state = "bear"
    elif price > e.iloc[-1] and slope > 0.5:
        state = "bull"
    else:
        state = "neutral"
    return {"state": state, "label": label, "span": span, "approx": span < 200}

def prepare_htf(htf, tf_label):
    """상위 프레임 데이터를 '봉이 완성되는 시각' 기준으로 정리 (진행 중인 봉은 쓰지 않음)"""
    up = UPPER_TF.get(tf_label)
    if htf is None or len(htf) == 0 or up is None:
        return None
    h = htf.reset_index(drop=True).copy()
    done = (_naive(h['time']) + HTF_DELTA[up]).to_numpy(dtype='datetime64[ns]')
    return {"df": h, "done": done, "label": up}

def mtf_at(pack, t64):
    if pack is None:
        return None
    k = int(np.searchsorted(pack['done'], t64, side='right'))
    return htf_regime(pack['df'].iloc[:k], pack['label'])

REGIME_SMA = 200          # 일봉 거시 추세 기준선 (단순이평)
REGIME_SLOPE_N = 20       # 기울기 판단 구간 (봉)

def daily_regime(df):
    """
    일봉 데이터 '안에서' 200일 단순이평의 위치·기울기로 거시 추세 판정 (외부 호출 없음).
    스크리너와 상세 분석(1일 프레임)이 같은 함수를 써서 판정이 뒤집히지 않게 함.
      bear    : 종가 < 200일선 이고 200일선이 아직 내려가는 중  → 반등(CHoCH)은 데드캣으로 보고 매수 차단
      bull    : 종가 > 200일선 이고 200일선이 올라가는 중
      neutral : 그 외 (200일선 아래라도 기울기가 멈추면 무릎 매수 후보를 막지 않음)
    """
    c = df['close'].iloc[:-1] if len(df) > 1 else df['close']        # 진행 중인 봉 제외
    base = {"label": "일봉", "span": REGIME_SMA, "approx": False, "kind": "SMA"}
    if len(c) < REGIME_SMA + REGIME_SLOPE_N:
        return {"state": "n/a", **base}
    sma = c.rolling(REGIME_SMA).mean()
    s_now, s_prev, px = float(sma.iloc[-1]), float(sma.iloc[-1 - REGIME_SLOPE_N]), float(c.iloc[-1])
    if px < s_now and s_now < s_prev:
        state = "bear"
    elif px > s_now and s_now > s_prev:
        state = "bull"
    else:
        state = "neutral"
    return {"state": state, **base, "sma": s_now, "gap_pct": px / s_now - 1, "slope_pct": s_now / s_prev - 1}

def _features(d):
    """분석 구간(d)에서 점수·SMC 판정에 필요한 원시 변수를 계산 (d 안의 데이터만 사용)"""
    n = len(d)
    w = d.tail(RANGE_N)
    price = float(d['close'].iloc[-1])
    hi, lo = float(w['high'].max()), float(w['low'].min())
    rng = max(hi - lo, 1e-12)
    pos = (price - lo) / rng  # 0 = 구간 바닥, 1 = 구간 천장
    dd = 1 - price / hi if hi > 0 else 0.0

    # --- 추세 ---
    ema20 = _val(d, 'EMA_20', default=price)
    ema50 = _val(d, 'EMA_50', default=price)
    ema50_prev = _val(d, 'EMA_50', -11, default=ema50)
    ema_long = _val(d, 'EMA_100', default=None)
    atr_s = d['ATR_PCT'].dropna() if 'ATR_PCT' in d.columns else pd.Series(dtype=float)
    atr_med = max(float(atr_s.median()) if len(atr_s) else 0.02, 1e-4)
    atr_now = float(atr_s.iloc[-1]) if len(atr_s) else atr_med
    atr_abs = _val(d, 'ATR_ABS', default=None)
    if atr_abs is None or atr_abs <= 0:
        atr_abs = price * atr_now
    slope = (ema50 / ema50_prev - 1) / atr_med if ema50_prev else 0.0  # 변동성 대비 기울기
    comp = atr_now / atr_med < 0.85  # ATR 수축
    up = price > ema20 > ema50
    down = price < ema20 < ema50
    flat = abs(slope) < 1.0
    crack = price < ema20 and ema20 > ema50
    rebound = ema20 < price < ema50

    # --- 볼린저-켈트너 스퀴즈 ---
    sq_arr = d['SQUEEZE'].to_numpy(dtype=bool) if 'SQUEEZE' in d.columns else np.zeros(n, dtype=bool)
    sq_on = bool(sq_arr[-1])
    sq_cnt = _trail_true(sq_arr)
    sq_release = (not sq_on) and bool(sq_arr[-4:-1].any())
    bb_mid = _val(d, 'BB_MID', default=price)
    dir_up = price > bb_mid
    bbw_now = _val(d, 'BBW', default=None)
    bbw_hist = w['BBW'].dropna() if 'BBW' in w.columns else pd.Series(dtype=float)
    bbw_pct = float((bbw_hist <= bbw_now).mean()) if (bbw_now is not None and len(bbw_hist)) else 1.0

    # --- 확정 피벗 구조 ---
    ih, il = _pivot_idx(d, 'PIV_H'), _pivot_idx(d, 'PIV_L')
    enough = len(ih) >= 2 and len(il) >= 2
    HH = LH = HL = LL = False
    if enough:
        ph, pl = d['PIV_H'].to_numpy(dtype=float), d['PIV_L'].to_numpy(dtype=float)
        HH, LH = bool(ph[ih[-1]] > ph[ih[-2]]), bool(ph[ih[-1]] < ph[ih[-2]])
        HL, LL = bool(pl[il[-1]] > pl[il[-2]]), bool(pl[il[-1]] < pl[il[-2]])

    # --- 거래량 ---
    vol = d['volume']
    vol_base = float(vol.tail(60).median())
    vol_base = vol_base if vol_base > 0 else 1.0
    vr = float(vol.tail(10).mean()) / vol_base
    dry = vr < 0.85
    r20 = d.tail(20)
    up_v = r20.loc[r20['close'] >= r20['open'], 'volume'].mean()
    dn_v = r20.loc[r20['close'] < r20['open'], 'volume'].mean()
    up_v = 0.0 if pd.isna(up_v) else float(up_v)
    dn_v = 0.0 if pd.isna(dn_v) else float(dn_v)
    ud = up_v / dn_v if dn_v > 0 else (2.0 if up_v > 0 else 1.0)

    r10 = d.tail(10)
    bar_rng = (r10['high'] - r10['low']).replace(0, np.nan)
    low_pos = (r10['low'] - lo) / rng
    high_pos = (r10['high'] - lo) / rng
    upper_wick = (r10['high'] - r10[['open', 'close']].max(axis=1)) / bar_rng
    sell_climax = bool(((r10['volume'] > 2.5 * vol_base) & (r10['close'] < r10['open']) & (low_pos < 0.25)).any())
    dist_climax = bool(((r10['volume'] > 2.0 * vol_base) & (upper_wick > 0.4) & (high_pos > 0.75)).any())
    wick_cnt = int((upper_wick > 0.4).sum())
    wick_cluster = wick_cnt >= 3 and pos >= 0.6

    pr20 = price / float(d['close'].iloc[-21]) - 1 if n > 25 else 0.0
    bull_obv = _flag(d, 'BULL_OBV')   # add_indicators에서 미리 계산 (셋업 판정과 동일한 기준을 공유)
    bear_obv = False
    if n > 25 and 'OBV' in d.columns:
        obv_chg = float(d['OBV'].iloc[-1] - d['OBV'].iloc[-21])
        bear_obv = bool(abs(obv_chg) > vol_base * 2 and pos >= 0.6 and pr20 >= -0.01 and obv_chg < 0)
    vol_exhaust_up = pos >= 0.7 and pr20 > 0.03 and vr < 0.85  # 가격은 오르는데 거래량이 마르는 손바꿈 의심

    # --- 모멘텀 다이버전스 (RSI / MACD 히스토그램) ---
    bull_rsi, bull_macd = _flag(d, 'BULL_DIV_RSI'), _flag(d, 'BULL_DIV_MACD')  # 벡터 연산 결과 재사용
    dv_h = _divergence(d, 'H')
    bear_rsi, bear_macd = bool(dv_h['rsi'] and pos >= 0.5), bool(dv_h['macd'] and pos >= 0.5)

    # --- 볼륨 프로파일 (POC / 밸류 에어리어 / 매물대 벽) ---
    vp = _volume_profile(w)
    tol = price * max(atr_now, 0.005)
    if vp:
        poc, vah, val = vp['poc'], vp['vah'], vp['val']
        overhead = float(vp['hist'][vp['centers'] > price].sum() / vp['total'])  # 현재가 위쪽에 쌓인 매물 비중
    else:
        poc = vah = val = None
        overhead = 0.5
    poc_state = _poc_state(w, price, poc, tol)
    va_pos = 'none' if vp is None else ('above' if price > vah else 'below' if price < val else 'inside')
    cl12 = d['close'].tail(12)
    va_break_up = bool(vp and va_pos == 'above' and (cl12.iloc[:-1] <= vah).any())          # 최근 VAH 아래에서 올라온 상방 돌파
    va_hold = bool(vp and va_pos == 'above' and (d['close'].tail(3) > vah).all())            # 3봉 연속 VAH 위 안착
    va_support = bool(vp and va_pos == 'above' and float(d['low'].tail(10).min()) <= vah + tol)  # VAH 리테스트 후 지지
    va_fail = bool(vp and va_pos != 'above' and (cl12 > vah).any())                          # 돌파 실패(되밀림)
    wall_above = bool(vp and overhead >= 0.55 and price < poc)                               # 두꺼운 위쪽 매물벽

    # --- 진바닥 조건 / SSL 스윕: add_indicators의 벡터 연산 결과를 읽어 단일 기준 유지 ---
    is_crashed = _flag(d, 'CRASHED')
    is_consolidating = _flag(d, 'CONSOLIDATING')
    ssl_sweep = _flag(d, 'SSL_SWEEP')
    triple = {"crashed": is_crashed, "consolidating": is_consolidating, "hl": HL}
    return NS(**locals())

def _setup_items_at(d, idx=-1):
    """특정 봉에서의 Phase 1 셋업 항목별 충족 여부 (미리 계산된 컬럼 조회 → O(1))"""
    return {"crashed": _flag(d, 'CRASHED', idx), "consolidating": _flag(d, 'CONSOLIDATING', idx),
            "exhaustion": _flag(d, 'EXHAUSTION', idx), "ssl": _flag(d, 'SSL_SWEEP', idx)}

def _setup_ok_at(d, idx=-1):
    return _flag(d, 'SETUP_OK', idx)

def analyze_market_cycle(df, mtf=None, macro=None, with_facts=True):
    d = df.tail(200)
    F = _features(d)
    n, price, pos = F.n, F.price, F.pos

    # ---------- 1. 추세 (EMA) ----------
    t = {
        "하락": 25 if (F.down and F.slope < -1.0) else 15 if F.down else 8 if (price < F.ema50 and F.slope < 0) else 0,
        "매집": 25 if (F.flat and not F.up) else 15 if F.rebound else 0,
        "상승": 25 if (F.up and F.slope >= 1.0) else 15 if F.up else 8 if price > F.ema20 else 0,
        "분배": 12 if F.crack else 12 if (F.flat and price >= F.ema50) else 0,  # 20EMA 이탈만으로는 분배로 단정하지 않음
    }

    # ---------- 2. 위치 (범위 내 위치 12점 + 볼륨 프로파일 13점) ----------
    pos_pts = {
        "하락": 12 if pos <= 0.5 else 6 if pos <= 0.7 else 0,
        "매집": 12 if pos <= 0.3 else 6 if pos <= 0.45 else 0,
        "상승": 12 if pos >= 0.45 else 5 if pos >= 0.3 else 0,
        "분배": 12 if pos >= 0.7 else 6 if pos >= 0.55 else 0,
    }
    vp_pts = {
        "상승": 13 if (F.va_pos == 'above' and F.va_hold and (F.va_support or F.va_break_up)) else 10 if F.va_pos == 'above'
                else 7 if (F.va_pos == 'inside' and F.poc_state in ('support', 'above')) else 0,
        "매집": 13 if (F.va_break_up and F.va_hold) else 9 if (F.poc_state == 'support' or F.va_support)
                else 6 if (F.va_pos == 'inside' and F.poc_state == 'above') else 3 if F.va_pos == 'inside' else 0,
        "분배": 13 if (F.va_fail or (F.va_pos == 'below' and pos >= 0.5)) else 9 if F.poc_state == 'resist'
                else 5 if (F.va_pos == 'inside' and F.poc_state == 'below') else 0,
        "하락": 13 if (F.va_pos == 'below' and F.wall_above) else 9 if F.va_pos == 'below'
                else 6 if F.poc_state in ('resist', 'below') else 0,
    }
    p = {k: pos_pts[k] + vp_pts[k] for k in PHASE_ORDER}

    # ---------- 3. 파동 (확정 피벗 구조) ----------
    if F.enough:
        wv = {
            "하락": 25 if (F.LH and F.LL) else 12 if F.LL else 0,
            "매집": 25 if (F.HL and not F.HH) else 10 if (not F.HL and not F.LL) else 0,
            "상승": 25 if (F.HH and F.HL) else 12 if F.HL else 0,
            "분배": 25 if (F.LH and not F.LL) else 10 if (F.HH and not F.HL) else 0,
        }
    else:
        wv = {"하락": 5, "매집": 10, "상승": 5, "분배": 10}

    # ---------- 4. 수급 (거래량 + 모멘텀 다이버전스 + 스퀴즈) ----------
    exhaust = F.sell_climax or F.bull_obv or F.bull_rsi or F.bull_macd
    v_up = 25 if (F.ud > 1.2 and F.vr >= 0.9) else 12 if F.ud > 1.0 else 0
    if F.vol_exhaust_up:
        v_up = min(v_up, 5)  # 거래량이 마르는 상승은 '건강한 상승'으로 보지 않음
    v = {
        "하락": min(25, (25 if (F.ud < 0.8 and not exhaust) else 10 if F.ud < 1.0 else 0)
                    + (6 if (F.sq_release and not F.dir_up) else 0)),
        "매집": min(25, (12 if F.sell_climax else 0) + (8 if F.bull_obv else 0) + (8 if F.bull_rsi else 0)
                    + (8 if F.bull_macd else 0) + (4 if (F.bull_rsi and F.bull_macd) else 0)
                    + (6 if (F.sq_on and F.sq_cnt >= 3) else 0) + (4 if (F.sq_release and F.dir_up) else 0)
                    + (4 if (F.dry or F.comp) else 0) + (3 if F.ud >= 1.0 else 0)),
        "상승": min(25, v_up + (6 if (F.sq_release and F.dir_up) else 0)),
        "분배": min(25, (12 if F.dist_climax else 0) + (8 if F.wick_cluster else 0) + (8 if F.bear_obv else 0)
                    + (8 if F.bear_rsi else 0) + (8 if F.bear_macd else 0) + (4 if (F.bear_rsi and F.bear_macd) else 0)
                    + (10 if F.vol_exhaust_up else 0) + (8 if (F.ud < 1.0 and pos >= 0.6) else 0)),
    }
    totals = {k: t[k] + p[k] + wv[k] + v[k] for k in PHASE_ORDER}

    # ---------- SMC: IBSL / ISSL / CHoCH ----------
    # 리페인팅 방지: 진행 중일 수 있는 마지막 봉을 제외한 '확정 마감 봉'만으로 신호를 판정합니다.
    # (가격·손절·익절 등 실행 정보는 아래에서 현재가 price를 그대로 씁니다)
    nc = n if (df.attrs.get('closed') or n <= 1) else n - 1       # 마감 봉만 받은 경우 한 번 더 빼면 이틀 전 봉으로 판정하게 됨
    dc = d.iloc[:nc]
    price_c = float(dc['close'].iloc[-1])
    ibsl = _val(dc, 'IBSL', default=None)
    issl = _val(dc, 'ISSL', default=None)
    atr_abs = F.atr_abs
    atr_c = _val(dc, 'ATR_ABS', default=atr_abs) or atr_abs
    trigger_level = ibsl + CHOCH_BREAK_ATR * atr_c if ibsl is not None else None
    bear_break = bool(issl is not None and price_c < issl - 0.1 * atr_c)  # 직전 저점 종가 이탈 (Bearish CHoCH)

    ev = dc['BULL_CHOCH'].to_numpy(dtype=bool) if 'BULL_CHOCH' in dc.columns else np.zeros(nc, dtype=bool)
    m = min(CHOCH_WINDOW, nc)
    hits = np.flatnonzero(ev[nc - m:])
    choch, setup_grade = None, None
    # 3중 교차 검증 현황: ① SSL 스윕 ② 모멘텀 다이버전스 ③ 구조 반전(CHoCH)
    conf_items = {"ssl": _flag(dc, 'SSL_SWEEP'), "div": _flag(dc, 'SETUP_DIV'), "choch": False}
    if len(hits):
        j = nc - m + int(hits[-1])
        lv = float(dc['BRK_LVL'].iloc[j])
        since = dc['close'].iloc[j:]   # 확정 마감 봉의 종가만 안착 여부로 계산
        choch = {"level": lv, "age": nc - 1 - j, "bars_above": len(since), "held": bool((since > lv).all())}
        # 돌파 직전 SETUP_LOOKBACK봉 안의 셋업 등급을 조회 (컬럼 조회 → 루프 없음)
        win = dc.iloc[max(j - SETUP_LOOKBACK, 0):j + 1]
        if 'SETUP_A' in win.columns and bool(win['SETUP_A'].any()):
            setup_grade = 'A'          # 바닥 조건 + SSL 스윕 + 다이버전스까지 교차 검증
        elif 'SETUP_OK' in win.columns and bool(win['SETUP_OK'].any()):
            setup_grade = 'B'          # 바닥 조건만 충족
        if 'SSL_SWEEP' in win.columns:
            conf_items = {"ssl": bool(win['SSL_SWEEP'].any()), "div": bool(win['SETUP_DIV'].any()), "choch": True}
    setup_ctx = setup_grade is not None
    trigger = bool(choch and choch["held"] and choch["bars_above"] >= CHOCH_SETTLE and not bear_break)
    pending = bool(choch and choch["held"] and choch["bars_above"] < CHOCH_SETTLE and not bear_break)
    recent_choch30 = bool(ev[-30:].any())
    setup_items = _setup_items_at(dc)
    setup_now = _setup_ok_at(dc)
    # 추격 판정은 '지금 사는 가격'(현재가) 기준으로 계산
    extended = bool(trigger and ibsl is not None and (price - choch["level"]) / atr_abs > CHOCH_EXT_ATR)

    veto = bool(mtf and mtf.get("state") == "bear" and MTF_VETO_RATIO > 0)
    if bear_break:
        entry = "WHIPSAW" if recent_choch30 else "DOWN"
    elif (trigger or pending) and veto:
        entry = "BLOCKED"
    elif trigger:
        entry = "TRIGGER" if setup_ctx else "BREAKOUT"  # 바닥 셋업 없이 나온 돌파는 '무릎'이 아닌 단순 추세 돌파로 취급
    elif pending:
        entry = "PENDING"
    elif setup_now:
        entry = "SETUP"
    else:
        entry = "NONE"

    # ---------- 가짜 바닥 방어 보정 → SMC 게이트 ----------
    adjust = []
    bearflag = F.down and F.slope < BEARFLAG_SLOPE and (F.comp or F.sq_on or F.dry)
    if bearflag:
        totals["매집"] = max(0, totals["매집"] - BEARFLAG_PENALTY)
        adjust.append(f"급락 중 횡보(베어플래그) 의심 -{BEARFLAG_PENALTY}")
    if not all(F.triple.values()) and totals["매집"] > ACC_CAP_NO_TRIPLE:
        totals["매집"] = ACC_CAP_NO_TRIPLE
        adjust.append(f"진바닥 3박자 미충족 → 매집 상한 {ACC_CAP_NO_TRIPLE}")
    if veto and mtf.get("kind") == "SMA":
        # 일봉 200일선 모드: 돌파 매수만 차단(BLOCKED)하고, 매집 판정은 관심 종목 관찰용으로 남김
        adjust.append("200일선 아래 · 200일선 하락 중 → 돌파 매수 차단 (매집은 관찰만)")
    elif veto:
        totals["매집"] = int(totals["매집"] * (1 - MTF_VETO_RATIO))
        adjust.append(f"상위 프레임({mtf['label']}) 하락 → 매집 " + ("무효화" if MTF_VETO_RATIO >= 1 else "감점"))
    if bear_break:
        totals["매집"] = 0
        totals["상승"] = 0
        adjust.append("직전 저점(ISSL) 종가 이탈(Bearish CHoCH) → 매수 점수 0")
    if entry in ("TRIGGER", "BREAKOUT"):
        wgt = {'A': 1.0, 'B': 0.65}.get(setup_grade, 0.5)   # 교차 검증 수준에 따라 가점 차등
        bonus_acc = int(round(TRIGGER_BONUS_ACC * wgt))
        bonus_up = int(round(TRIGGER_BONUS_UP * wgt))
        totals["매집"] += bonus_acc
        totals["상승"] += bonus_up
        tag = {'A': "3중 교차 검증(A급 셋업)", 'B': "기본 셋업(B급)"}.get(setup_grade, "바닥 셋업 선행 미확인")
        adjust.append(f"Bullish CHoCH 확정 · {tag} → 매집 +{bonus_acc}, 상승 +{bonus_up}")
    totals = {k: int(min(100, max(0, vv))) for k, vv in totals.items()}

    phase = max(PHASE_ORDER, key=lambda k: totals[k])
    top = totals[phase]

    # ---------- 트레이딩 가이드용 가격대 ----------
    res = []
    if F.vah is not None: res.append(("밸류에어리어 상단(VAH)", F.vah))
    if F.poc is not None: res.append(("매물대 POC", F.poc))
    res.append((f"{len(d.tail(RANGE_N))}봉 고점", F.hi))
    if 'PIV_H' in d.columns:
        for i in _pivot_idx(d, 'PIV_H'):
            res.append(("직전 고점", float(d['PIV_H'].iloc[i])))
    levels = {"price": price, "atr_abs": atr_abs, "ibsl": ibsl, "issl": issl, "trigger": trigger_level,
              "poc": F.poc, "vah": F.vah, "val": F.val, "range_hi": F.hi, "range_lo": F.lo,
              "ema_long": F.ema_long, "resistances": res}

    info = {
        "phase": phase, "score": top, "totals": totals, "hl": bool(F.HL), "weak": top < 50, "bars": n,
        "triple": F.triple, "veto": veto, "bearflag": bool(bearflag), "adjust": adjust, "mtf": mtf,
        "entry": entry, "levels": levels, "extended": extended,
        "smc": {"choch": choch, "trigger": trigger, "pending": pending, "setup_now": setup_now,
                "setup_ctx": setup_ctx, "setup_items": setup_items, "bear_break": bear_break,
                "ibsl": ibsl, "issl": issl, "trigger_level": trigger_level,
                "setup_grade": setup_grade, "conf_items": conf_items},
        "facts": {},
    }
    if not with_facts:
        return info

    # ---------- 팩트체크 문구 ----------
    if F.up:
        f_ema = "20·50 이평선 위 정배열이며 중기 이평선이 " + ("가파르게 " if F.slope >= 1.0 else "완만하게 ") + "우상향 중입니다."
    elif F.down:
        f_ema = "20·50 이평선 아래 역배열로 " + ("이평선이 가파르게 하락하며 " if F.slope < -1.0 else "") + "하방 압력이 이어지고 있습니다."
    elif F.crack:
        f_ema = "상승 추세 중 20 이평선이 깨졌습니다. 단독으로는 분배 확정이 아니며 거래량·윗꼬리 확인이 필요합니다."
    elif F.flat:
        f_ema = "이평선이 평평하게 수렴하며 방향성을 탐색하는 횡보 구간입니다."
    elif F.rebound:
        f_ema = "50 이평선 아래이지만 20 이평선을 회복하며 반등을 시도 중입니다."
    else:
        f_ema = "20 이평선 아래로 밀려 있으나 추세는 뚜렷하지 않습니다."
    if bearflag:
        f_ema += f" 급락 추세 속 일시 횡보(베어플래그) 의심으로 매집 점수 -{BEARFLAG_PENALTY}점을 적용했습니다."
    if mtf is not None:
        lab = mtf['label']
        if mtf.get('kind') == "SMA":       # 일봉 내부 200일선 레짐
            src = f"{mtf['span']}일선"
            gap = f" (현재가 {mtf['gap_pct'] * 100:+.1f}%, 기울기 {'상승' if mtf['slope_pct'] > 0 else '하락'})" if 'gap_pct' in mtf else ""
        else:
            src = f"상위 프레임({lab}) 장기 추세" + (f"({mtf['span']}EMA 근사)" if mtf['approx'] else f"({mtf['span']}EMA)")
            gap = ""
        if mtf['state'] == "n/a":
            f_ema += f" {src} 판정에 필요한 데이터가 부족해 거시 추세 필터는 적용되지 않았습니다."
        elif mtf['state'] == "bear" and mtf.get('kind') == "SMA":
            f_ema += f" {src}{gap} 아래에서 200일선이 아직 내려가는 중이라, 반등 돌파가 나와도 매수를 차단합니다(데드캣 바운스 경계)."
        elif mtf['state'] == "bear":
            f_ema += (f" {src}{gap}가 하락 중이라 매집·반등 신호를 "
                      + ("무효 처리합니다(데드캣 바운스 경계)." if MTF_VETO_RATIO >= 1 else "감점합니다."))
        elif mtf['state'] == "bull":
            f_ema += f" {src}{gap}는 상승입니다."
        else:
            f_ema += f" {src}{gap}는 뚜렷하지 않습니다."

    pct = f"{pos * 100:.0f}%"
    nb = len(F.w)
    if pos <= 0.2:
        f_pos = f"최근 {nb}봉 범위의 하단 {pct} 지점으로 바닥권입니다."
    elif pos <= 0.45:
        f_pos = f"최근 {nb}봉 범위의 하단 {pct} 지점으로 저가 구간입니다."
    elif pos < 0.7:
        f_pos = f"최근 {nb}봉 범위의 {pct} 지점으로 중간대입니다."
    else:
        f_pos = f"최근 {nb}봉 범위의 {pct} 지점으로 고점권입니다."
    if F.vp:
        f_pos += f" 매물대 POC {_fmt_price(F.poc)} · 밸류에어리어 {_fmt_price(F.val)}~{_fmt_price(F.vah)}."
        if F.va_pos == 'above' and F.va_break_up:
            f_pos += " 가격이 밸류에어리어 상단(VAH)을 상방 돌파" + ("해 3봉 안착했습니다." if F.va_hold else "했으나 안착 확인 전입니다.")
        elif F.va_pos == 'above' and F.va_support:
            f_pos += " VAH를 리테스트하며 지지선으로 확인했습니다."
        elif F.va_pos == 'above':
            f_pos += " 가격이 밸류에어리어 위에 있습니다."
        elif F.va_pos == 'inside':
            f_pos += {"support": " POC를 지지선으로 확인했습니다.", "above": " 가격이 POC 위에 있습니다.",
                      "resist": " POC에 눌려 저항을 받고 있습니다.", "below": " 가격이 POC 아래에 있습니다."}.get(F.poc_state, "")
        else:
            f_pos += " 가격이 밸류에어리어 아래에 눌려 있습니다."
        if F.va_fail:
            f_pos += " 최근 VAH 돌파가 실패하고 되밀렸습니다(돌파 실패 주의)."
        f_pos += f" 위쪽 매물 비중 {F.overhead * 100:.0f}%" + (" — 두꺼운 매물벽입니다." if F.wall_above else ".")

    if not F.enough:
        f_wave = "아직 확정된 고점/저점 파동이 부족해 방향성을 탐색 중입니다."
    elif F.HH and F.HL:
        f_wave = "고점과 저점을 모두 높이는 상승 파동(HH/HL)이 살아 있습니다."
    elif F.LH and F.LL:
        f_wave = "고점과 저점이 모두 낮아지는 하락 파동(LH/LL)이 이어지고 있습니다."
    elif F.HL and not F.HH:
        f_wave = "고점은 못 넘었지만 저점을 높이고 있습니다(저점 상승). 매집 가능성을 시사합니다."
    elif F.LH and not F.LL:
        f_wave = "저점은 지켰지만 고점이 낮아지고 있습니다(고점 하락). 분배 가능성을 시사합니다."
    elif F.HH and not F.HL:
        f_wave = "고점은 높였지만 저점이 따라 오르지 못해 상승 힘이 약해지는 모습입니다."
    else:
        f_wave = "고점과 저점이 뚜렷한 방향 없이 혼조를 보이고 있습니다."
    mk = lambda ok: "✔" if ok else "✘"
    f_wave += (f" [진바닥 3박자] 장기선 이탈 {mk(F.triple['crashed'])} · 변동성 수축 {mk(F.triple['consolidating'])}"
               f" · 저점 상승(HL) {mk(F.triple['hl'])}")

    if F.sell_climax:
        f_vol = "저점권에서 투매성 대량 거래량(셀링 클라이맥스)이 나왔습니다. 매도 물량이 소진되는 신호일 수 있습니다."
    elif F.bull_obv:
        f_vol = "가격은 눌려 있는데 거래량 흐름(OBV)은 오르는 강세 다이버전스입니다. 조용한 매집 가능성이 있습니다."
    elif F.dist_climax:
        f_vol = "고점권에서 대량 거래량에도 윗꼬리가 길어지며 물량이 넘어가는 흔적(분배)이 보입니다."
    elif F.bear_obv:
        f_vol = "가격은 버티는데 거래량 흐름(OBV)은 꺾이는 약세 다이버전스입니다."
    elif F.ud > 1.2:
        f_vol = "상승봉 거래량이 하락봉보다 우세해 매수 수급이 강합니다."
    elif F.ud < 0.8:
        f_vol = "하락봉 거래량이 우세해 매도 압력이 큽니다."
    else:
        f_vol = "상승·하락 거래량이 비슷하게 균형을 이루고 있습니다."
    if F.bull_rsi and F.bull_macd:
        f_vol += " RSI·MACD 강세 다이버전스가 중복 포착되어 하락 에너지 고갈 가능성이 큽니다."
    elif F.bull_rsi:
        f_vol += " RSI 강세 다이버전스가 포착됐습니다(MACD는 미확인)."
    elif F.bull_macd:
        f_vol += " MACD 히스토그램 강세 다이버전스가 포착됐습니다(RSI는 미확인)."
    if F.bear_rsi and F.bear_macd:
        f_vol += " RSI·MACD 약세 다이버전스가 중복 포착되어 고점 모멘텀 약화(분배 가능성)가 의심됩니다."
    elif F.bear_rsi:
        f_vol += " RSI 약세 다이버전스가 포착됐습니다."
    elif F.bear_macd:
        f_vol += " MACD 히스토그램 약세 다이버전스가 포착됐습니다."
    if F.wick_cluster:
        f_vol += f" 고점권에서 윗꼬리 캔들이 최근 10봉 중 {F.wick_cnt}개 몰려 있습니다."
    if F.vol_exhaust_up:
        f_vol += " 가격은 오르는데 거래량이 마르고 있어 손바꿈(분배) 의심 구간입니다."
    if F.sq_on:
        f_vol += f" 볼린저 밴드가 켈트너 채널 안으로 수축한 스퀴즈가 {F.sq_cnt}봉째 이어져 돌파 직전 구간입니다."
    elif F.sq_release:
        f_vol += " 스퀴즈가 막 해제되며 " + ("상방" if F.dir_up else "하방") + " 이탈을 시도 중입니다."
    elif F.bbw_pct <= 0.15:
        f_vol += f" 볼린저 밴드폭이 최근 {len(F.bbw_hist)}봉 중 하위 {F.bbw_pct * 100:.0f}%로 좁습니다."
    if F.dry or F.comp:
        f_vol += " 거래량·변동성이 줄어드는 중입니다."

    ib, isl, tl = _fmt_price(ibsl), _fmt_price(issl), _fmt_price(trigger_level)
    gap = f"(현재 종가 대비 {(ibsl / price - 1) * 100:+.1f}%)" if ibsl else ""
    if entry in ("TRIGGER", "BREAKOUT"):
        f_smc = (f"Bullish CHoCH 확정: 하락 구조(LH)였던 시세가 직전 반등 고점(IBSL {_fmt_price(choch['level'])})을 "
                 f"{choch['age']}봉 전 강하게 상향 돌파한 뒤 {choch['bars_above']}봉 연속 안착했습니다. ")
        if setup_grade == 'A':
            f_smc += ("돌파 직전 바닥 셋업에 SSL 유동성 스윕과 모멘텀 다이버전스까지 동반되어 3중 교차 검증을 모두 충족했습니다(A급). "
                      "가장 높은 가점과 비중을 적용합니다.")
        elif setup_grade == 'B':
            miss = [lab for lab, ok in (("SSL 유동성 스윕", conf_items['ssl']), ("모멘텀 다이버전스", conf_items['div'])) if not ok]
            f_smc += (f"바닥 셋업(장기선 이탈·변동성 수축·소진 신호)은 확인됐으나 {' · '.join(miss)}이 빠져 교차 검증이 부족합니다(B급). 비중을 줄여 반영합니다.")
        else:
            f_smc += "다만 돌파 이전 바닥 셋업이 확인되지 않아 '무릎'보다는 단순 추세 돌파에 가깝습니다. 가점과 비중을 줄여 반영합니다."
        if extended:
            f_smc += (f" 다만 돌파선에서 {CHOCH_EXT_ATR} ATR 이상 벌어진 추격 구간이라 신규 진입을 차단했습니다. "
                      "돌파선(IBSL) 부근까지 리테스트를 기다리세요.")
    elif entry == "PENDING":
        f_smc = (f"IBSL({_fmt_price(choch['level'])}) 상향 돌파 직후입니다. 종가 안착이 "
                 f"{max(CHOCH_SETTLE - choch['bars_above'], 1)}회 더 확인되면 Bullish CHoCH로 확정합니다.")
    elif entry == "SETUP":
        it = setup_items
        f_smc = (f"Phase 1 셋업: 장기선 이탈 {mk(it['crashed'])} · 변동성 수축 {mk(it['consolidating'])} · "
                 f"소진 신호(투매/다이버전스) {mk(it['exhaustion'])} 충족. 매수 지시가 아닌 '관심 종목 편입' 상태입니다. "
                 f"SSL(직전 저점 아래 유동성) 스윕 후 회복 " + ("확인됨. " if it['ssl'] else "미확인. ")
                 + f"종가가 {tl} 위에 안착하면 CHoCH 트리거(IBSL {ib} {gap})입니다.")
    elif entry == "WHIPSAW":
        f_smc = (f"직전 저점(ISSL {isl})을 종가 기준으로 하향 이탈했습니다(Bearish CHoCH). "
                 "최근 반등은 가짜 반등(휩쏘)으로 규정하고 매수 점수를 0점으로 삭감했습니다.")
    elif entry == "BLOCKED":
        f_smc = "Bullish CHoCH 신호가 있으나 상위 프레임이 하락 추세라 데드캣 바운스로 간주해 매수 점수를 무효 처리합니다."
    elif entry == "DOWN":
        f_smc = (f"하락 구조 진행 중: 마감 종가({_fmt_price(price_c)})가 직전 저점(ISSL {isl}) 아래에 있습니다. "
                 f"IBSL {ib} {gap}을 돌파하기 전까지 구조 반전이 아닙니다.")
    else:
        f_smc = f"구조 반전 신호 없음. IBSL {ib} {gap} 돌파(Bullish CHoCH)와 ISSL {isl} 이탈(Bearish CHoCH)을 기준으로 관찰하세요."
    if macro and macro.get("fng") is not None:
        fg = macro["fng"]
        if fg <= 25:
            f_smc += f" (참고: 시장 심리 극단적 공포 F&G {fg} — 셋업 보조 정황, 점수에는 미반영)"
        elif fg >= 75:
            f_smc += f" (참고: 시장 심리 극단적 탐욕 F&G {fg} — 과열 주의, 점수에는 미반영)"

    info["facts"] = {"EMA": f_ema, "POS": f_pos, "WAVE": f_wave, "VOL": f_vol, "SMC": f_smc}
    return info

# ==========================================
# 매매 계획: ATR 손절·익절, 기대 손익비, 권장 비중
# ==========================================
def structural_target(L, price, atr):
    """현재가보다 RES_MIN_GAP_ATR(1 ATR) 이상 위에 있는 가장 가까운 저항(VAH·POC·전고점·범위 고점). 없으면 3 ATR 위."""
    cands = sorted((v, lab) for lab, v in (L.get('resistances') or [])
                   if v is not None and np.isfinite(v) and v > price + RES_MIN_GAP_ATR * atr)
    return cands[0] if cands else (price + TP_ATR_MULT * atr, f"ATR {TP_ATR_MULT}배")

def build_trade_plan(info, entry=None, assume_trigger=False):
    """진입가(기본: 현재가) 기준 SL/TP, 다음 저항까지의 손익비, 1% 룰 기반 권장 비중. 계산 불가면 None."""
    L = info['levels']
    price = float(L['price'] if entry is None else entry)
    atr = L['atr_abs']
    if not atr or atr <= 0 or price <= 0:
        return None

    sl_atr = price - SL_ATR_MULT * atr
    issl = L['issl']
    sl_struct = (issl - 0.2 * atr) if (issl is not None and issl < price) else None
    if sl_struct is not None and sl_struct >= sl_atr:
        sl, kind = sl_struct, "구조(직전 저점 아래)"
    else:
        sl, kind = sl_atr, f"ATR {SL_ATR_MULT}배"
    if sl > price - MIN_RISK_ATR * atr:
        sl, kind = price - MIN_RISK_ATR * atr, f"최소 손절폭 {MIN_RISK_ATR} ATR"
    risk = price - sl
    if risk <= 0:
        return None

    # ---------- 3분할 청산 ----------
    # 1차(생존형): 2 ATR. 단, 그 전에 저항이 있으면 저항 아래로 낮춤 (매물벽 위에 익절선을 두지 않음)
    res_up = sorted(v for lab, v in L['resistances'] if v is not None and v > price + 0.2 * atr)
    tp1 = price + TP1_ATR_MULT * atr
    tp1_label = f"ATR {TP1_ATR_MULT}배"
    if res_up and res_up[0] < tp1:
        tp1, tp1_label = res_up[0], "근접 저항"
    # 2차(구조적): 1차보다 위에 있는 가장 가까운 저항(VAH·POC·전고점), 없으면 3 ATR
    cands = sorted((v, lab) for lab, v in L['resistances']
                   if v is not None and v > max(tp1, price + RES_MIN_GAP_ATR * atr) + 1e-12)
    tp2, tp2_label = (cands[0][0], cands[0][1]) if cands else (price + TP_ATR_MULT * atr, f"ATR {TP_ATR_MULT}배")
    # 3차(추세 추종): 가격이 아니라 규칙 — 트레일링 스탑
    tp3_rule = f"진입 후 고점 대비 {TP3_TRAIL_ATR} ATR 하락 시 청산"
    if L.get('ema_long'):
        tp3_rule += f" (또는 {LONG_EMA}EMA {_fmt_price(L['ema_long'])} 종가 이탈 시)"

    # 2단계 청산용 '구조적 익절가': 현재가보다 1 ATR 이상 위에 있는 가장 가까운 매물대 저항 (없으면 3 ATR)
    tp_struct = structural_target(L, price, atr)

    w1, w2, w3 = TP_WEIGHTS
    rr_tp1 = (tp1 - price) / risk
    rr_tp2 = (tp2 - price) / risk
    rr = rr_tp2
    # 분할 청산 기준 기대 손익비 (3차는 최소 2차 수준에서 청산된다고 보수적으로 가정)
    rr_blend = w1 * rr_tp1 + (w2 + w3) * rr_tp2
    risk_pct = risk / price * 100
    risk_cap = min(MAX_POSITION_PCT, RISK_PER_TRADE / risk_pct * 100)  # 1% 룰: 손절 시 총자산의 1% 손실이 되는 비중
    state = "TRIGGER" if assume_trigger else info['entry']
    # 신규 진입 원천 차단 조건 (비중을 줄이는 것이 아니라 0%로 막음)
    blocked = None
    if info.get('extended') and not assume_trigger:
        blocked = f"추격 구간 — 돌파선에서 {CHOCH_EXT_ATR} ATR 이상 벌어졌습니다"
    elif rr_blend < RR_MIN:
        blocked = f"분할 청산 기대 손익비 1:{rr_blend:.1f}이 최소 기준 1:{RR_MIN}에 못 미칩니다"
    scale = 0.0 if blocked else (0.4 if rr_blend < 2 else 0.7 if rr_blend < 3 else 1.0)

    conf, notes = 1.0, []
    mtf = info['mtf']
    if mtf is None or mtf.get('state') in ('n/a', 'neutral'):
        conf *= 0.85
        notes.append("상위 프레임 확신 부족 ×0.85")
    if state == "BREAKOUT":
        conf *= 0.5
        notes.append("바닥 셋업 없는 단순 돌파 ×0.5")
    elif state != "TRIGGER":
        conf *= 0.5
        notes.append("CHoCH 트리거 없는 진입 ×0.5")
    elif info['smc'].get('setup_grade') == 'B' and not assume_trigger:
        conf *= 0.75   # A급(3중 교차 검증)만 최대 비중
        notes.append("3중 교차 검증 미충족(B급 셋업) ×0.75")
    if info['weak']:
        conf *= 0.7
        notes.append("국면 신호 약함 ×0.7")
    position_pct = 0.0 if blocked else round(risk_cap * scale * conf, 1)

    return {"entry": price, "sl": sl, "sl_kind": kind, "sl_pct": (sl / price - 1) * 100,
            "tp1": tp1, "tp1_pct": (tp1 / price - 1) * 100, "tp1_label": tp1_label, "tp1_w": w1,
            "tp2": tp2, "tp2_label": tp2_label, "tp2_pct": (tp2 / price - 1) * 100, "tp2_w": w2,
            "tp3_rule": tp3_rule, "tp3_w": w3,
            "rr": rr, "rr_tp1": rr_tp1, "rr_tp2": rr_tp2, "rr_blend": rr_blend,
            "rr_basis": tp2_label, "risk_pct": risk_pct,
            "tp_struct": tp_struct[0], "tp_struct_label": tp_struct[1], "tp_struct_pct": (tp_struct[0] / price - 1) * 100,
            "rr_struct": (tp_struct[0] - price) / risk,
            "risk_cap": risk_cap, "scale": scale, "conf": conf, "notes": notes,
            "position_pct": position_pct, "blocked": blocked}

@st.cache_data(ttl=300)
def cached_phase_history(df, htf_pack=None, bars=HIST_BARS, min_start=60, daily=False):
    """최근 bars봉만, 각 시점에서 '그 시점까지의 데이터'로 다시 판별한 국면 구간 (검증용 · 연산량 제한)"""
    start = max(len(df) - bars, min_start)
    if start >= len(df):
        return []
    tn = _naive(df['time']).to_numpy(dtype='datetime64[ns]')
    labels = []
    for i in range(start, len(df)):
        sub = df.iloc[:i + 1]
        mtf_i = daily_regime(sub) if daily else mtf_at(htf_pack, tn[i])       # 화면 판정과 같은 거시 필터
        labels.append(analyze_market_cycle(sub, mtf_i, None, False)['phase'])
    runs = []
    for k, ph in enumerate(labels):
        if runs and runs[-1][0] == ph:
            runs[-1][2] = k
        else:
            runs.append([ph, k, k])
    merged = []  # 3봉 미만의 짧은 깜빡임은 직전 국면에 흡수
    for r in runs:
        if merged and (r[2] - r[1] + 1 < 3 or merged[-1][0] == r[0]):
            merged[-1][2] = r[2]
        else:
            merged.append(r)
    return [(str(df['time'].iloc[start + r[1]]), str(df['time'].iloc[start + r[2]]), r[0]) for r in merged]

def calculate_fibonacci_levels(df, is_commodity=False, window=RANGE_N):
    recent = df.tail(window)
    hi = float(recent['high'].max())
    lo = float(recent['low'].min())
    diff = max(hi - lo, 1e-12)
    ratios = (0.236, 0.382, 0.5) if is_commodity else (0.382, 0.618, 0.786)
    buy = [(f"{i + 1}차({r})", hi - diff * r) for i, r in enumerate(ratios)]
    sell = [("1차(0.764)", hi - diff * 0.236), ("2차(전고점)", hi), ("3차(확장 1.272)", hi + diff * 0.272)]
    return {'high': hi, 'low': lo, 'fib_1': buy[0][1], 'fib_2': buy[1][1], 'fib_3': buy[2][1], 'buy': buy, 'sell': sell}

# ==========================================
# 화면 구성 요소
# ==========================================
def render_phase_legend():
    with st.expander("📌 시장 국면 가이드 (매집 → 상승 → 분배 → 하락)", expanded=False):
        st.markdown("- 🔵 **매집**: `[바닥권 횡보 · 거래량 감소 · 저점 상승]` - 셋업 확인 후 CHoCH 트리거에서만 매수")
        st.markdown("- 🟢 **상승**: `[정배열 · 고점/저점 상승]` - 보유 유지, 눌림목만 매수 (추격 주의)")
        st.markdown("- 🟣 **분배**: `[고점권 거래량 폭증 · 윗꼬리 · 고점 하락]` - 신규 매수 금지, 분할 매도")
        st.markdown("- 🔴 **하락**: `[역배열 · 거래량 동반 하락]` - 매수 보류 (떨어지는 칼날)")
        st.markdown("- 🧲 **Phase 1 셋업**: `[장기선 이탈 + 변동성 수축 + 소진 신호]` → 관심 종목 편입 (매수 아님)")
        st.markdown("- 🎯 **Phase 2 트리거**: `[종가가 직전 반등 고점(IBSL)을 돌파·안착 = Bullish CHoCH]` → 실전 매수 타점")
        st.markdown("- 🅰️ **A급 트리거**: `[SSL 유동성 스윕 + 모멘텀 다이버전스 + CHoCH]` 3중 교차 검증 → 최대 비중")
        st.markdown("- 💰 **청산**: `1차 50%(구조적 저항 · 도달 시 손절선을 본절로)` → `잔여 50%(트레일링 스탑: 고점 − 3 ATR)`")
        st.markdown("- ⚠️ **3박자·매집 점수는 '관심 종목' 기준일 뿐**입니다. 실제 매수는 맨 위 결론이 🟢 매수 실행일 때만 하세요.")

def render_fact_box(facts):
    with st.container(border=True):
        st.markdown("##### 📝 4대 팩트체크 + SMC")
        st.markdown(f"- **[추세 EMA]**: {facts['EMA']}")
        st.markdown(f"- **[위치 POS]**: {facts['POS']}")
        st.markdown(f"- **[파동 WAVE]**: {facts['WAVE']}")
        st.markdown(f"- **[수급 VOL]**: {facts['VOL']}")
        st.markdown(f"- **[구조 SMC]**: {facts['SMC']}")

def _render_plan(plan, rate, title, show_entry=True, show_size=False):
    def fmt(v): return f"₩{v * rate:,.0f}"
    st.markdown(f"**{title}**")
    if show_entry:
        st.markdown(f"- 진입 기준가: {fmt(plan['entry'])}")
        st.markdown(f"- 🛑 권장 손절선(무효화 라인): {fmt(plan['sl'])} ({plan['sl_pct']:+.1f}%) · 기준: {plan['sl_kind']}")
    st.markdown("- 🎯 **2단계 청산** (매도 규칙(추세 추종 A)과 같은 기준)")
    st.markdown(f"    - 1차 (물량 50%, 구조적 익절 · {plan['tp_struct_label']}): "
                f"{fmt(plan['tp_struct'])} ({plan['tp_struct_pct']:+.1f}%) · 손익비 1:{plan['rr_struct']:.1f}")
    st.markdown(f"    - ⚠️ 1차 도달 시 **잔여 물량의 손절선을 진입가({fmt(plan['entry'])})로 상향 조정**해 "
                "무위험(Risk-Free) 트레이딩으로 전환하세요.")
    st.markdown(f"    - 잔여 (물량 50%, 추세 추종): {plan['tp3_rule']} — 손절선은 올리기만 하고 내리지 않습니다.")
    st.markdown(f"- ⚖️ 기대 손익비(참고): 1 : {plan['rr_blend']:.1f} · 손절폭 {plan['risk_pct']:.1f}%")
    if not show_size:
        st.caption("진입 가격·수량·공통 손절가는 맨 위 결론과 🧮 2분할 진입 플랜을 따르세요.")
    elif plan['blocked']:
        st.markdown(f"- 📦 권장 비중: **0% (신규 진입 차단)** — {plan['blocked']}")
    else:
        extra = (" · " + ", ".join(plan['notes'])) if plan['notes'] else ""
        st.markdown(f"- 📦 권장 비중(1차 진입 총량): **총자산의 약 {plan['position_pct']}%** "
                    f"(1회 허용 손실 {RISK_PER_TRADE}% ÷ 손절폭 {plan['risk_pct']:.1f}% = 최대 {plan['risk_cap']:.1f}%, "
                    f"손익비 보정 ×{plan['scale']}{extra})")

def render_trade_guide(info, fibs, curr, rate):
    def fmt(v): return f"₩{v * rate:,.0f}"

    mk = lambda ok: "✔" if ok else "✘"
    sell_line = " | ".join(f"{lab}: {fmt(p)}" + (" (도달)" if curr >= p else "") for lab, p in fibs['sell'])
    entry, ph, smc, L = info['entry'], info['phase'], info['smc'], info['levels']

    if entry in ("TRIGGER", "BREAKOUT"):
        ci = smc.get('conf_items') or {}
        grade = smc.get('setup_grade')
        st.markdown(f"**[3중 교차 검증]** ① SSL 유동성 스윕 {mk(ci.get('ssl'))} · ② 모멘텀 다이버전스 {mk(ci.get('div'))} "
                    f"· ③ 구조 반전 CHoCH {mk(ci.get('choch'))}"
                    + (f" → **{grade}급 셋업**" if grade else " → 셋업 미확인"))
        if info['extended']:
            st.error(f"🚫 추격 매수 금지: 돌파선(IBSL {fmt(smc['choch']['level'])}) 근처 리테스트 대기 — "
                     f"돌파 후 {CHOCH_EXT_ATR} ATR 이상 벌어져 신규 진입 비중을 0%로 차단했습니다.")
        elif entry == "TRIGGER" and grade == 'A':
            st.success("🎯 Phase 2 트리거 (A급): 유동성 스윕 + 다이버전스 + CHoCH가 모두 교차 검증된 최우선 매수 타점입니다.")
        elif entry == "TRIGGER":
            st.success("🎯 Phase 2 트리거 (B급): 바닥 셋업 → Bullish CHoCH 확정. 교차 검증 일부 미충족이라 비중을 줄여 진입하세요.")
        else:
            st.warning("📈 Bullish CHoCH는 확정됐지만 바닥 셋업이 선행되지 않았습니다. 저점 매수가 아닌 추세 돌파 진입이므로 비중을 절반 이하로 줄여 분할 접근하세요.")
        plan = build_trade_plan(info)
        if plan:
            _render_plan(plan, rate, "[청산 계획]", show_entry=False)
        else:
            st.markdown("- ATR을 계산할 수 없어 손절·익절 라인을 산정하지 못했습니다.")
        st.markdown(f"- 리테스트 참고선: IBSL {fmt(smc['choch']['level'])} (종가 이탈 시 신호 실패)")
        if info['phase'] in ("상승",):
            st.markdown("**[매도 참고 가격대 (피보나치)]**")
            st.markdown(f"- {sell_line}")
    elif entry == "PENDING":
        st.info(f"⏳ IBSL 돌파 직후입니다. 종가 안착 확인 전이므로 매수를 보류하세요. (돌파선 {fmt(smc['choch']['level'])})")
    elif entry == "SETUP":
        st.warning("🧲 Phase 1 셋업: 관심 종목에 편입하세요. 아직 매수 지시가 아닙니다.")
        it = smc['setup_items']
        st.markdown(f"- 체크: 장기선 이탈 {mk(it['crashed'])} · 변동성 수축 {mk(it['consolidating'])} · "
                    f"소진 신호 {mk(it['exhaustion'])} · SSL 스윕 후 회복 {mk(it['ssl'])}")
        if smc['trigger_level'] is not None:
            st.markdown(f"- 🎯 트리거 조건: 종가가 **{fmt(smc['trigger_level'])}** (IBSL {fmt(smc['ibsl'])} + {CHOCH_BREAK_ATR} ATR) 위에 {CHOCH_SETTLE}회 안착")
            preview = build_trade_plan(info, entry=smc['trigger_level'], assume_trigger=True)
            if preview:
                _render_plan(preview, rate, "[트리거 발생 시 청산 계획 (미리보기)]", show_entry=False)
        st.markdown(f"- 무효화: 종가가 직전 저점(ISSL {fmt(smc['issl'])}) 아래로 내려가면 셋업 폐기")
    elif entry == "WHIPSAW":
        st.error("🪤 가짜 반등(휩쏘): 직전 저점을 종가 기준으로 이탈했습니다. 매수 점수를 0점으로 삭감했고 매수를 보류하세요.")
    elif entry == "BLOCKED":
        _m = info.get('mtf') or {}
        st.error("🚫 Bullish CHoCH가 나왔지만 " + ("200일선 아래에서 200일선이 아직 내려가는 중입니다."
                 if _m.get('kind') == "SMA" else "상위 프레임이 하락 추세입니다.") + " 데드캣 바운스로 보고 매수를 보류하세요.")
    elif ph == "분배":
        st.error("🟣 분배 국면입니다. 신규 매수를 금지하고 보유분은 분할 매도를 검토하세요.")
        st.markdown("**[매도 참고 가격대 (피보나치)]**")
        st.markdown(f"- {sell_line}")
    elif ph == "상승":
        st.markdown("**[눌림목 참고 계획]** (CHoCH 트리거 없는 기존 상승 추세 · 비중 보수적)")
        plan = build_trade_plan(info)
        if plan:
            _render_plan(plan, rate, "눌림목 참고 계획 (매수 신호 아님)")
        st.markdown("**[매도 참고 가격대 (피보나치)]** (고점권 접근 시 매도 규칙(추세 추종 A)으로 확인)")
        st.markdown(f"- {sell_line}")
    elif ph == "매집":
        st.info("🔵 매집 정황은 있으나 CHoCH 트리거 전입니다. 종가가 IBSL을 돌파·안착할 때까지 매수를 보류하고 관찰하세요.")
        if smc['trigger_level'] is not None:
            st.markdown(f"- 🎯 트리거 조건: 종가가 **{fmt(smc['trigger_level'])}** 위에 {CHOCH_SETTLE}회 안착")
    else:
        st.error("📉 하락 국면입니다. 구조 반전(Bullish CHoCH) 전까지 현금 비중을 유지하고 매수를 보류하세요.")
        if smc['trigger_level'] is not None:
            st.markdown(f"- 반전 확인선: 종가가 **{fmt(smc['trigger_level'])}** 위로 안착하면 구조 반전 후보")

    if info['weak']:
        st.caption("신호가 약해 국면 전환기일 수 있습니다. 단정적인 판단은 피하세요.")
    st.caption("※ 진입 신호는 마감이 확정된 봉만으로 판정합니다(진행 중인 봉 제외 → 장중 신호 깜빡임 방지). "
               "손절·익절 가격은 현재가 기준으로 계산됩니다.")
    st.caption("※ 규칙 기반 참고 지표이며 수익을 보장하지 않습니다. 투자 판단과 책임은 본인에게 있습니다.")

def build_chart(df, fibs, rate=1.0, history=None, info=None, plan=None, extra_lines=None, zones=None):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25], vertical_spacing=0.03)
    if history:
        for x0, x1, ph in history:
            fig.add_vrect(x0=x0, x1=x1, fillcolor=PHASE_META[ph]['color'], opacity=0.12,
                          layer="below", line_width=0, row=1, col=1)
    fig.add_trace(go.Candlestick(x=df['time'], open=df['open'] * rate, high=df['high'] * rate,
                                 low=df['low'] * rate, close=df['close'] * rate, name='Price'), row=1, col=1)
    if 'EMA_20' in df.columns:
        fig.add_trace(go.Scatter(x=df['time'], y=df['EMA_20'] * rate, line=dict(color='orange', width=1), name='EMA 20'), row=1, col=1)
    fig.add_hline(y=fibs['fib_1'] * rate, line_dash="dot", line_color="orange", row=1, col=1)
    fig.add_hline(y=fibs['fib_3'] * rate, line_dash="dot", line_color="red", row=1, col=1)

    # --- SMC 구조선: IBSL(직전 반등 고점) 주황 점선 / ISSL(직전 저점) 붉은 점선 ---
    if info is not None:
        lv = info.get('levels', {})
        if lv.get('ibsl'):
            fig.add_hline(y=lv['ibsl'] * rate, line_dash="dash", line_color="#ffa726", line_width=1.5,
                          annotation_text="IBSL (돌파 기준)", annotation_position="top left", row=1, col=1)
        if lv.get('issl'):
            fig.add_hline(y=lv['issl'] * rate, line_dash="dash", line_color="#ef5350", line_width=1.5,
                          annotation_text="ISSL (무효화)", annotation_position="bottom left", row=1, col=1)

    # --- 매수 마커: CHoCH가 확정된 봉의 저가 아래에 녹색 삼각형 ---
    if 'BULL_CHOCH_CONFIRMED' in df.columns:
        msk = df['BULL_CHOCH_CONFIRMED'].fillna(False).astype(bool)
        if bool(msk.any()):
            fig.add_trace(go.Scatter(x=df.loc[msk, 'time'], y=df.loc[msk, 'low'] * rate * 0.985,
                                     mode='markers', name='CHoCH 확정',
                                     marker=dict(symbol='triangle-up', size=13, color='#26a69a',
                                                 line=dict(width=1, color='#0b5e55'))), row=1, col=1)

    # --- 현재 진입 타점이면 손절·1차 익절 라인 표시 ---
    if plan is not None:
        fig.add_hline(y=plan['sl'] * rate, line_dash="dot", line_color="#ef5350", line_width=2,
                      annotation_text="SL 손절", annotation_position="right", row=1, col=1)
        tp_y = plan.get('tp_struct', plan['tp1'])
        fig.add_hline(y=tp_y * rate, line_dash="dot", line_color="#26a69a", line_width=2,
                      annotation_text="1차 익절(50%)", annotation_position="right", row=1, col=1)
    # --- ICT 수요 구간 (주봉 오더블록·FVG) ---
    for z in (zones or []):
        fig.add_hrect(y0=z['lo'] * rate, y1=z['hi'] * rate, fillcolor="#26a69a", opacity=0.12, line_width=0,
                      annotation_text=z['kind'], annotation_position="top left", row=1, col=1)
    # --- 추가 가로선 (매도 계산기: 평단가·트레일링 스탑 등) ---
    for y, label, color in (extra_lines or []):
        if y is not None and np.isfinite(y):
            fig.add_hline(y=y * rate, line_dash="dashdot", line_color=color, line_width=2,
                          annotation_text=label, annotation_position="right", row=1, col=1)

    colors = ['#26a69a' if r['close'] >= r['open'] else '#ef5350' for _, r in df.iterrows()]
    fig.add_trace(go.Bar(x=df['time'], y=df['volume'], marker_color=colors, name='Volume'), row=2, col=1)
    fig.update_layout(height=600, margin=dict(l=0, r=0, t=0, b=0), xaxis_rangeslider_visible=False)
    return fig

# ==========================================
# 결론 판정 (상세 화면·스크리너 공용): 🔴 절대 매수 금지 / ⏳ 관심 종목·관망 / 🟢 매수 실행
# ==========================================
VERDICT_STYLE = {
    "NO":   dict(title="🔴 절대 매수 금지", bg="#c62828"),
    "WAIT": dict(title="⏳ 관망 — 아직 사지 마세요", bg="#ef8f00"),
    "BUY":  dict(title="🟢 매수 실행", bg="#2e7d32"),
}


def action_verdict(info, plan=None):
    """기존 엔진 상태(entry·phase·MTF) → 초보자용 3단 결론. 🟢는 '바닥 셋업 후 돌파 확정(TRIGGER)'일 때만."""
    entry, ph = info.get('entry'), info.get('phase')
    smc = info.get('smc') or {}
    mtf = info.get('mtf') or {}
    trig = smc.get('trigger_level')

    def v(kind, *reasons, trigger=None):
        return dict(kind=kind, reasons=list(reasons), trigger=trigger)

    if entry == "WHIPSAW":
        return v("NO", "가짜 반등(휩쏘): 종가가 직전 저점(ISSL) 아래로 떨어졌습니다.", "다음 바닥 셋업이 나올 때까지 사지 않습니다.")
    if entry == "DOWN":
        return v("NO", "하락 구조 진행 중: 종가가 직전 저점 아래에 있습니다.", "떨어지는 칼날 구간입니다. 현금을 유지하세요.")
    if entry == "BLOCKED":
        return v("NO", "200일선 아래에서, 200일선이 아직 내려가는 중에 나온 반등입니다 (데드캣 경계).",
                 "200일선 하락이 멈추거나 가격이 200일선을 되찾을 때까지 기다립니다.")
    if entry == "TRIGGER":
        if info.get('extended'):
            return v("WAIT", "바닥 셋업 후 돌파는 확정됐지만 이미 많이 올랐습니다 (추격 구간).",
                     "돌파선 근처로 되돌림(리테스트)이 오면 아래 플랜의 2차 가격에서 삽니다.",
                     trigger=(smc.get('choch') or {}).get('level'))
        if plan and plan.get('blocked'):
            return v("WAIT", "바닥 셋업 후 돌파는 확정됐지만 손익비가 기준에 못 미칩니다.", plan['blocked'])
        return v("BUY", "바닥 셋업 → 돌파(Bullish CHoCH) 확정: 무릎 매수 조건을 모두 충족했습니다.",
                 "아래 플랜대로 1차를 지금 사고, 체결 즉시 공통 손절가에 스탑 주문을 걸어 두세요.")
    if entry == "BREAKOUT":
        return v("WAIT", "돌파는 했지만 그 전에 바닥 셋업이 없었습니다 — 무릎이 아니라 단순 추세 돌파입니다.",
                 "이 전략에서는 사지 않고 관망합니다. 다음 바닥 셋업을 기다리세요.")
    if entry == "PENDING":
        return v("WAIT", "돌파 직후입니다. 종가 안착(2봉 연속 돌파선 위)을 확인하는 중입니다.",
                 "안착이 확인되면 🟢 매수 실행으로 바뀝니다. 미리 사지 마세요.", trigger=trig)
    if entry == "SETUP":
        return v("WAIT", "바닥 셋업이 성립했습니다 → 관심 종목에 넣으세요. 아직 매수 신호가 아닙니다.",
                 "종가가 트리거 가격 위로 돌파·안착하면 🟢 매수 실행으로 바뀝니다.", trigger=trig)
    if ph == "하락" or mtf.get('state') == "bear":
        return v("NO", "하락 추세(역배열)입니다.", "구조 반전과 바닥 셋업이 나오기 전까지 현금을 유지합니다.", trigger=trig)
    if ph == "분배":
        return v("NO", "분배(고점권) 국면입니다. 신규 매수 금지.", "보유 중이면 매도 규칙(추세 추종 A)에서 청산 계획을 확인하세요.")
    if ph == "매집":
        return v("WAIT", "매집 정황은 있지만 바닥 셋업·돌파 전입니다.", "관심 종목에 두고 셋업 성립과 트리거 돌파를 기다립니다.", trigger=trig)
    return v("WAIT", "상승 추세 진행 중이지만 새 매수 신호는 없습니다.", "추격하지 말고 다음 바닥 셋업이나 돌파선 리테스트를 기다립니다.", trigger=trig)


# ==========================================
# 2분할 진입 플랜 (1차 50% 돌파 확정 · 2차 50% 돌파선 리테스트 · 공통 손절 1개 · 1% 룰)
# ==========================================
SPLIT_COST = 0.0015            # 편도 수수료+슬리피지 가정 (손실 계산에 포함)
US_QTY_DEC_MAX = 4             # 미국 주식 소수점 매수 자릿수 (이 이하 자릿수는 '주', 그보다 많으면 코인 '개'로 표시)
CRYPTO_QTY_DEC = 8             # 코인 수량 자릿수 (업비트 등 최소 단위)


def _qty_floor(q, qty_dec):
    if qty_dec is None:
        return q
    f = 10 ** qty_dec
    return math.floor(q * f) / f


def entry_plan_2split(info, curr, equity, rate=1.0, qty_dec=0, override=None):
    """
    기본 플랜
      1차 50% : 돌파 확정 가격 (이미 확정이면 현재가, 아직이면 트리거 가격)
      2차 50% : 돌파선(IBSL) 리테스트 가격 — 돌파 후 되돌림에서 지지 확인 시
      손절    : 2차 가격 기준 구조적 손절 (직전 저점 아래 또는 1.5 ATR, 최소 0.8 ATR) — 두 차수 공통
      총액    : 두 차수 모두 체결 후 손절되면 총자산 × (1% × 신뢰도 보정) 만큼만 잃도록 역산, 한 종목 최대 30%
    가격은 원 단위(표시 통화)로 계산해 반환. 계산 불가면 None.
    """
    L, smc = info['levels'], info['smc']
    atr = L.get('atr_abs')
    if not atr or atr <= 0 or not curr:
        return None
    entry = info.get('entry')
    choch_lv = (smc.get('choch') or {}).get('level')
    if entry in ("TRIGGER", "BREAKOUT", "PENDING") and choch_lv:
        p1, base, stage1 = float(curr), float(choch_lv), "now"          # 이미 돌파: 1차는 지금, 2차는 돌파한 선 리테스트
    elif smc.get('trigger_level') and L.get('ibsl'):
        p1, base, stage1 = float(smc['trigger_level']), float(L['ibsl']), "trigger"
    else:
        return None
    p2 = base if base < p1 else p1 - 0.5 * atr
    ref = build_trade_plan(info, entry=p2, assume_trigger=True)
    ref1 = build_trade_plan(info, entry=p1, assume_trigger=(entry != "TRIGGER"))
    if not ref or not ref1:
        return None
    sl = ref['sl']
    if override:
        p1 = override.get('p1', p1 * rate) / rate
        p2 = override.get('p2', p2 * rate) / rate
        sl = override.get('sl', sl * rate) / rate
    conf = max(0.1, float(ref1.get('conf', 1.0)))
    risk_eff = RISK_PER_TRADE * conf
    P1, P2, SL = p1 * rate, p2 * rate, sl * rate
    if not (P1 > SL and P2 > SL):
        return dict(err="매수가가 손절가보다 낮거나 같습니다. 손절가 아래에서는 사지 않습니다.", p1=P1, p2=P2, sl=SL)
    loss = [(p * (1 + SPLIT_COST) - SL * (1 - SPLIT_COST)) / p for p in (P1, P2)]      # 금액 1원당 손절 시 손실 비율
    total = equity * risk_eff / 100 / (0.5 * loss[0] + 0.5 * loss[1])
    capped = total > equity * MAX_POSITION_PCT / 100
    total = min(total, equity * MAX_POSITION_PCT / 100)
    rows, cum_loss = [], 0.0
    for n, (p, lf) in enumerate(zip((P1, P2), loss), start=1):
        q = _qty_floor(total * 0.5 / p, qty_dec)
        amt = q * p
        cum_loss += amt * lf
        rows.append(dict(n=n, price=p, qty=q, amount=amt, cum_loss=cum_loss, cum_loss_pct=cum_loss / equity * 100))
    return dict(err=None, p1=P1, p2=P2, sl=SL, sl_pct=(SL / P1 - 1) * 100, rows=rows, stage1=stage1,
                total=sum(r['amount'] for r in rows), risk_eff=risk_eff, notes=ref1.get('notes', []), capped=capped,
                tp_struct=ref1['tp_struct'] * rate, tp_struct_label=ref1['tp_struct_label'],
                chase=(P2 < (base - 0.5 * atr) * rate))


def _won(v, small=False):
    return "-" if v is None else (f"₩{v:,.2f}" if small else f"₩{v:,.0f}")


def order_hint(lad, rate, small=False):
    """'지금' 차수가 있을 때 주문 방법 한 줄: 다음 날 시가 매수 · 상한 = 신호 종가 +3% (갭 분석 결과)"""
    if not lad or lad.get('err') or not lad.get('now') or not lad.get('cap_px'):
        return None
    us = bool(rate) and abs(float(rate) - 1.0) > 1e-9
    how = ("미국 정규장 시작용 지정가 (데이마켓·프리마켓 말고 정규장)" if us
           else "장 시작 전 동시호가(08:30~09:00)에 지정가")
    return (f"🛒 주문: **다음 날 시가에 매수** — {how} **{_wu(lad['cap_px'], rate, small)}** "
            f"(신호 종가 {_wu(lad['ref_px'], rate, small)} +{OPEN_CAP_PCT:g}%). 시가가 이 아래면 시가에 체결되고, "
            f"+{OPEN_CAP_PCT:g}% 넘게 갭상승하면 건너뜁니다. 종가 지정가로 기다리면 좋은 신호를 놓칩니다(검증).")


def _wu(v, rate, small=False):
    """원화 + 달러 병기 (미국 주식·코인처럼 원화로 환산해 보여 줄 때). 주문 화면에는 달러 값을 넣으세요"""
    s_ = _won(v, small)
    try:
        if v is not None and rate and abs(float(rate) - 1.0) > 1e-9:
            usd = float(v) / float(rate)
            s_ += f" (${usd:,.2f})" if usd >= 1 else f" (${usd:,.4f})"
    except Exception:
        pass
    return s_


def _qty_txt(q, qty_dec):
    try:
        if float(q).is_integer():                   # 주 단위로 산 경우 (소수점 모드여도 1.0000주 대신 1주)
            return f"{int(q):,}주"
    except Exception:
        pass
    if qty_dec == 0:
        return f"{int(q):,}주"
    if qty_dec is None:
        return f"{q:,.4f}"
    if qty_dec <= US_QTY_DEC_MAX:                   # 미국 주식 소수점 (토스 등)
        return f"{q:,.{qty_dec}f}주"
    return f"{q:,.{qty_dec}f}".rstrip("0").rstrip(".") + "개"


def render_action_banner(v, plan2, info, curr, rate, qty_dec, equity):
    """대시보드 최상단: 지금 해야 할 행동 1개 + 숫자 (가격·수량·손절)"""
    sty = VERDICT_STYLE[v['kind']]
    st.markdown(
        f"""<div style="background:{sty['bg']};color:#fff;padding:16px 20px;border-radius:12px;margin:2px 0 10px 0">
<div style="font-size:28px;font-weight:800;line-height:1.25">{sty['title']}</div>
<div style="font-size:15px;opacity:.95;margin-top:6px">{'<br>'.join(v['reasons'])}</div></div>""",
        unsafe_allow_html=True)
    small = curr * rate < 1000
    m1, m2, m3, m4 = st.columns(4)
    ok_plan = plan2 is not None and not plan2.get('err')
    if v['kind'] == "BUY" and ok_plan:
        r1, r2 = plan2['rows']
        m1.metric("① 1차 매수 (지금)", _won(r1['price'], small), _qty_txt(r1['qty'], qty_dec), delta_color="off")
        m2.metric("② 2차 매수 (리테스트)", _won(r2['price'], small), _qty_txt(r2['qty'], qty_dec), delta_color="off")
        m3.metric("③ 공통 손절가", _won(plan2['sl'], small), f"{plan2['sl_pct']:+.1f}%", delta_color="off")
        m4.metric("④ 총 매수 금액", _won(plan2['total']), f"총자산의 {plan2['total'] / equity * 100:.1f}%", delta_color="off")
    elif v['kind'] == "WAIT" and v.get('trigger') and ok_plan:
        m1.metric("① 트리거 가격 (종가 기준)", _won(v['trigger'] * rate, small), f"현재가 대비 {(v['trigger'] / curr - 1) * 100:+.1f}%", delta_color="off")
        m2.metric("② 돌파 시 손절가", _won(plan2['sl'], small), f"{plan2['sl_pct']:+.1f}%", delta_color="off")
        m3.metric("③ 돌파 시 총 매수 금액", _won(plan2['total']), f"총자산의 {plan2['total'] / equity * 100:.1f}%", delta_color="off")
        m4.metric("④ 지금 권장 비중", "0%")
    else:
        mtf = info.get('mtf') or {}
        L = info.get('levels') or {}
        m1.metric("① 지금 권장 비중", "0%")
        m2.metric("② 200일선", _won(mtf['sma'] * rate, small) if mtf.get('sma') else "N/A",
                  f"현재가 대비 {(mtf['sma'] / curr - 1) * 100:+.1f}%" if mtf.get('sma') else None, delta_color="off")
        m3.metric("③ 직전 저점 (ISSL)", _won(L['issl'] * rate, small) if L.get('issl') else "N/A")
        m4.metric("④ 트리거 가격", _won(v['trigger'] * rate, small) if v.get('trigger') else "N/A")
    st.caption("⚠️ 3박자·매집 점수는 **관심 종목 편입 기준**일 뿐입니다. 실제 매수는 이 결론이 **🟢 매수 실행**(바닥 셋업 후 돌파 확정)일 때만 하세요.")


def render_entry_plan(v, plan2, info, curr, rate, qty_dec, equity):
    """🧮 2분할 진입 플랜: 그대로 따라 할 주문표 + 가격 직접 수정"""
    expanded = v['kind'] == "BUY"
    with st.expander("🧮 2분할 진입 플랜 (1차 50% 돌파 확정 · 2차 50% 리테스트 · 공통 손절 · 1% 룰)", expanded=expanded):
        if plan2 is None:
            st.caption("돌파 기준선(IBSL)이나 ATR을 계산할 수 없어 플랜을 만들 수 없습니다.")
            return
        small = curr * rate < 1000
        if st.checkbox("가격 직접 수정", value=False, key=f"ep_edit_{info.get('bars')}"):
            e1, e2, e3 = st.columns(3)
            fmt_in = "%.2f" if small else "%.0f"
            o = dict(p1=e1.number_input("1차 매수가", min_value=0.0, value=float(round(plan2['p1'], 2)), format=fmt_in),
                     p2=e2.number_input("2차 매수가", min_value=0.0, value=float(round(plan2['p2'], 2)), format=fmt_in),
                     sl=e3.number_input("공통 손절가", min_value=0.0, value=float(round(plan2['sl'], 2)), format=fmt_in))
            o = {k: val for k, val in o.items() if isinstance(val, (int, float))}
            plan2 = entry_plan_2split(info, curr, equity, rate, qty_dec, override=o) or plan2
        if plan2.get('err'):
            st.error(plan2['err'])
            return
        r1, r2 = plan2['rows']
        when1 = "지금 (돌파 확정됨)" if plan2['stage1'] == "now" else "종가가 트리거 가격 위로 마감·안착한 다음 날"
        tbl = pd.DataFrame([
            {"차수": "1차 (50%)", "언제": when1, "가격": _won(r1['price'], small), "수량": _qty_txt(r1['qty'], qty_dec),
             "금액": _won(r1['amount']), "여기까지 산 뒤 손절 시 손실": f"{_won(r1['cum_loss'])} ({r1['cum_loss_pct']:.2f}%)"},
            {"차수": "2차 (50%)", "언제": "돌파선까지 되돌림 후 지지 확인 시 (지정가)", "가격": _won(r2['price'], small),
             "수량": _qty_txt(r2['qty'], qty_dec), "금액": _won(r2['amount']),
             "여기까지 산 뒤 손절 시 손실": f"{_won(r2['cum_loss'])} ({r2['cum_loss_pct']:.2f}%)"},
            {"차수": "🛑 손절", "언제": "1차 체결 즉시 스탑(감시) 주문 · 두 차수 공통", "가격": _won(plan2['sl'], small),
             "수량": "전량", "금액": "-", "여기까지 산 뒤 손절 시 손실": "-"},
        ])
        st.dataframe(tbl, hide_index=True)
        st.markdown(f"- 총 매수 금액: **{_won(plan2['total'])}** (총자산의 {plan2['total'] / equity * 100:.1f}%) · "
                    f"적용 리스크 {plan2['risk_eff']:.2f}%"
                    + (f" ({', '.join(plan2['notes'])})" if plan2['notes'] else ""))
        st.markdown(f"- 청산: 1차 50%는 **{_won(plan2['tp_struct'], small)}** ({plan2['tp_struct_label']})에서 익절, "
                    "잔여 50%는 트레일링 스탑(고점 − 3 ATR) — 매도 규칙(추세 추종 A)에서 매일 확인")
        if plan2['capped']:
            st.warning(f"손절폭이 좁아 계산된 금액이 한 종목 최대 비중({MAX_POSITION_PCT:g}%)을 넘어서 {MAX_POSITION_PCT:g}%로 제한했습니다.")
        if plan2['chase']:
            st.warning("⚠️ 2차 가격이 돌파선보다 한참 아래입니다. 이건 리테스트가 아니라 하락 중 물타기입니다. 가격을 다시 확인하세요.")
        if any(r['qty'] == 0 for r in plan2['rows']):
            st.warning("한 차수의 수량이 0입니다 (1주 가격이 배정 금액보다 큼). 이 종목은 1회 진입으로 나누거나 매수하지 않는 편이 맞습니다.")
        if v['kind'] != "BUY":
            st.info("지금은 🟢 매수 실행 상태가 아니므로, 이 표는 **조건이 충족됐을 때의 예약 계획**입니다. 지금 주문하지 마세요.")
        st.caption(f"※ 손실에는 편도 {SPLIT_COST * 100:.2f}%의 수수료·슬리피지를 포함했습니다. 수량 방식·총자산은 사이드바에서 바꿀 수 있습니다.")



# ==========================================
# ICT 분석 (주봉 구간·방향 + 일봉 진입) — 마감 확정 봉만 사용, 미래 참조 없음
#   주봉: 수요 구간(Order Block · FVG), 딜링 레인지(할인/프리미엄 · OTE), 스윙 구조(HH/HL)
#   일봉: ① 유동성 스윕 후 회복 → ② CHoCH 확정 → ③ 돌파선 리테스트  (3단 분할 매수 사다리)
# ==========================================
ICT_W_PIV = 2             # 주봉 스윙 고점·저점 확정에 필요한 좌우 봉 수
ICT_RANGE_W = 52          # 딜링 레인지 기간 (주)
ICT_DISP_ATR = 1.2        # 변위(강한 양봉) 기준: 몸통 ≥ 주봉 ATR × 1.2, 직전 5주 고점 돌파
ICT_OB_LOOK = 3           # 변위 직전 몇 주 안의 마지막 음봉을 오더블록으로 볼지
ICT_MAX_ZONES = 4         # 화면에 보여 줄 수요 구간 최대 개수
ICT_ZONE_TOL_ATR = 1.0    # 수요 구간 '도달'로 볼 거리 (일봉 ATR 배수)
ICT_SWEEP_N = 10          # 1차(스윕 후 회복) 매수가 유효한 기간 (일봉)
ICT_SWEEP_MEM = 40        # CHoCH·리테스트 단계에서 인정할 스윕의 최대 경과 봉수
ICT_LIQ_N = 20            # 스윕 대상 유동성: 직전 20봉 최저가 (또는 현재가 아래 확정 저점)
ICT_FRACTAL = 2           # CHoCH 기준 반등 고점: 좌우 2봉 프랙털
ICT_DISCOUNT_SWEEP = 0.0  # 수요 구간이 없어도 스윕을 인정할 레인지 위치 (0 = 수요 구간 근처 스윕만 인정, 예: 0.15 = 하위 15%)
ICT_RETEST_N = 5          # 3차(리테스트) 매수가 유효한 기간 (일봉)
ICT_RETEST_ATR = 0.5      # 돌파선 ± 이 배수(ATR) 안으로 되돌아오면 리테스트
ICT_STOP_BUF_ATR = 0.25   # 무효화 손절 = 스윕 저점 − 0.25 ATR
ICT_LADDER = (0.3, 0.3, 0.4)   # 1차 스윕 후 회복 / 2차 CHoCH / 3차 리테스트
WEEKLY_DOWN_RISK_MULT = 0.5   # 주봉 하락 추세(주봉 CHoCH 전)일 때 일봉 매수 리스크 배수 (0으로 바꾸면 이 구간 매수 차단)
WEEKLY_SWEEP_RISK_MULT = 0.75 # 주봉 저점 스윕 후 회복(추세 전환 초기)일 때 리스크 배수
W_SWEEP_N = 8                 # 주봉 스윕을 인정할 최근 주 수
ICT_WEAK_FILTER_MULT = 0.75   # 보조 필터 충족이 2개 미만이면 리스크 배수
ICT_SWEEP_EXT_ATR = 1.0       # 1차 신호 종가보다 이 배수(ATR) 이상 오르면 '1차 되돌림 대기'(추격 방지)
GRADE_B_MULT = 0.5            # B급(조건부) 신호의 리스크 배수 (GRADE_ACTIVE일 때만)
GRADE_ACTIVE = False          # 등급으로 매수 여부·비중을 바꿀지. 검증(2019~2026, 43종목)에서 A급이 B급보다 나빠 지금은 참고 표시만
ICT_MIN_STOP_PCT = 3.0        # 손절폭 최소값(%): 검증에서 손절폭 3% 이하 신호는 손절 비율 73~87%로 잡음에 털림
ICT_MIN_STOP_ATR = 1.0        # 손절폭 최소값(ATR 배수) — 둘 중 넓은 쪽 적용
APP_VERSION = "v2.6.2 (2026-12-26 · 📅 장기 투자 탭·중·장기 알림에 다음 실적 발표일 표시 · 🇰🇷 코스피200 목록 새 주소·200종목 갱신 · 바닥 흔적 찾기 조회 실패 집계 보완 · 금리 화면 대기 시간 단축 · 📊 바닥 확인에 거래량 흔적 1개 이상 필수 · 돌파 거래량 표시 · 📂 섹터마다 상위 기업 최대 10종목 (바닥 흔적 찾기도 같은 목록) (장기·전문가·종목 상세) · 장 마감 후 당일 봉 반영 · 가치 점수 v2.7 · 금리 자료 대체 연결)"
ICT_BOX_SWEEP = False         # 박스권 스윕(와이코프 스프링) 인정 — v1.0 검증(2019~2026, 43종목)에서 신호 9건·효과 없음(OOS 소폭 악화)으로 끔
BOX_MIN_N, BOX_MAX_N = 4, 15  # 박스로 볼 봉 수 범위
BOX_MAX_RANGE_ATR = 1.5       # 박스 높이(고가−저가)가 이 배수(ATR) 이하일 때만 박스로 인정 (BTC 2026-10-30~11-03 박스 ≈ 0.6 ATR)
BOX_VOL_MULT = 1.5            # 스프링 봉 거래량 ≥ 최근 20봉 중앙값 × 1.5
ICT_COOLDOWN_N = 0            # 손절 후 휴식 봉수 — v1.0 검증(실전 청산 기준)에서 IS 효과 미미(+0.03R), OOS 악화(−0.08R)로 끔. 0이면 휴식 없음
ICT_WEAK_CONFIRM = True       # 스윕 당일 + 주봉 하락 + 보조 필터 2개 이하이면 하루 더 확인 (v1.1 검증 항목: False = 바로 1차)
ICT_ZONE_MAX_WEEKS = 26       # v1.1: 최근 26주 안에 생긴 주봉 수요 구간만 사용 (검증: 신호당 +0.06R, 앞·뒤 기간 모두 개선 · 0 = 전체, v1.0)
V11_FIRST_ONLY = True         # v1.1: 1차(스윕 후 회복)에만 사고 2·3차 추가 매수는 하지 않음 (검증: 2·3차는 랜덤 진입보다 −0.22R)
GRADE_RULES = dict(pos=0.5, filters=4, space_r=2.0, stop_pct=10.0)   # A급 조건: 레인지 50% 아래 · 보조 필터 4개 · 위 공간 2R · 손절폭 10%


def to_weekly(d):
    """일봉(마감 봉) → 주봉. 마지막 주는 아직 진행 중일 수 있어 제외 (추가 API 호출 없음)"""
    x = d[['time', 'open', 'high', 'low', 'close', 'volume']].copy()
    x['time'] = pd.to_datetime(x['time'])
    w = (x.set_index('time').resample('W-MON', label='left', closed='left')
         .agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'})
         .dropna(subset=['close']).reset_index())
    return w.iloc[:-1].reset_index(drop=True) if len(w) > 1 else w


def _weekly_zones(w):
    """주봉 수요 구간: ① 오더블록(강한 상승 변위 직전의 마지막 음봉) ② 상승 FVG(3봉 가격 공백). 이후 주봉 종가가 아래로 깨면 무효."""
    if len(w) < 12:
        return [], None
    o, h, l, c = (w[k].to_numpy(dtype=float) for k in ('open', 'high', 'low', 'close'))
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr_w = pd.Series(tr).rolling(10, min_periods=5).mean().to_numpy()
    tm = pd.to_datetime(w['time']).to_numpy()
    zones = []
    for i in range(6, len(w)):
        if not np.isfinite(atr_w[i]):
            continue
        if c[i] - o[i] >= ICT_DISP_ATR * atr_w[i] and c[i] > h[i - 5:i].max():
            j = next((k for k in range(i - 1, max(i - 1 - ICT_OB_LOOK, -1), -1) if c[k] < o[k]), None)
            if j is not None:
                zones.append(dict(kind="주봉 오더블록", lo=float(l[j]), hi=float(max(o[j], c[j])), i=i, t=tm[j],
                                  known=tm[i] + np.timedelta64(7, 'D')))
        if i >= 2 and l[i] > h[i - 2] and (l[i] - h[i - 2]) >= 0.3 * atr_w[i] and c[i - 1] > o[i - 1]:
            zones.append(dict(kind="주봉 FVG", lo=float(h[i - 2]), hi=float(l[i]), i=i, t=tm[i - 1],
                              known=tm[i] + np.timedelta64(7, 'D')))
    valid = []
    for z in zones:
        if ICT_ZONE_MAX_WEEKS and z['i'] < len(w) - ICT_ZONE_MAX_WEEKS:
            continue                              # 너무 오래전에 생긴 구간은 쓰지 않음 (검증용 설정)
        after = c[z['i'] + 1:]
        if not (after < z['lo']).any():          # 주봉 종가가 구간 아래로 마감한 적이 없어야 유효
            valid.append(z)
    valid.sort(key=lambda z: z['hi'], reverse=True)
    merged = []                                   # 겹치는 구간은 하나로
    for z in valid:
        if merged and z['hi'] >= merged[-1]['lo'] and z['lo'] <= merged[-1]['hi']:
            m = merged[-1]
            m.update(lo=min(m['lo'], z['lo']), hi=max(m['hi'], z['hi']), known=min(m['known'], z['known']),
                     kind=m['kind'] if m['kind'] == z['kind'] else "주봉 OB+FVG")
        else:
            merged.append(dict(z))
    return merged, (float(atr_w[-1]) if np.isfinite(atr_w[-1]) else None)


def _weekly_structure(w, k=ICT_W_PIV):
    """주봉 확정 스윙으로 방향 판단: HH+HL = 상승, LH+LL = 하락, 그 외 = 전환·횡보"""
    h, l = w['high'].to_numpy(dtype=float), w['low'].to_numpy(dtype=float)
    n = len(w)
    ph = [i for i in range(k, n - k) if h[i] == h[i - k:i + k + 1].max()]
    pl = [i for i in range(k, n - k) if l[i] == l[i - k:i + k + 1].min()]
    if len(ph) < 2 or len(pl) < 2:
        return dict(bias="판단 불가", hh=None, hl=None)
    hh, hl = h[ph[-1]] > h[ph[-2]], l[pl[-1]] > l[pl[-2]]
    bias = "상승" if (hh and hl) else "하락" if (not hh and not hl) else "전환·횡보"
    return dict(bias=bias, hh=bool(hh), hl=bool(hl), last_ph=float(h[ph[-1]]), last_pl=float(l[pl[-1]]))


W_STATE_META = {
    "W_UP":    dict(label="상승 추세 (주봉 HH·HL)", short="상승", icon="🟢"),
    "W_CHOCH": dict(label="추세 전환 시도 (주봉 CHoCH)", short="전환 시도", icon="🔵"),
    "W_SWEEP": dict(label="하락 추세 · 주봉 저점 스윕 후 회복 (전환 초기 신호)", short="하락·스윕", icon="🟡"),
    "W_DOWN":  dict(label="하락 추세 진행 중 (주봉 CHoCH 전)", short="하락", icon="🔴"),
    "W_RANGE": dict(label="횡보·방향 불분명", short="횡보", icon="⚪"),
    "W_NA":    dict(label="판단 불가 (주봉 데이터 부족)", short="-", icon="⚪"),
}


def weekly_ict(w, px):
    """
    주봉 ICT로 장기 추세 판정 (완성된 주봉만 사용).
      W_UP    : 최근 확정 스윙 고점·저점이 모두 상승 (HH·HL) — 상승 추세
      W_CHOCH : 하락 구조의 마지막 반등 고점(Lower High)을 주봉 종가로 돌파 — 추세 전환 시도
      W_SWEEP : 하락 구조에서 최근 주봉이 직전 스윙 저점을 쓸고 종가 회복 — 전환 초기 신호(아직 CHoCH 전)
      W_DOWN  : 하락 구조 진행 중 (CHoCH 전)
      W_RANGE : 그 외
    level = 주봉 CHoCH 기준선(마지막 Lower High), dist = 현재가 대비 거리
    """
    out = dict(state="W_NA", level=None, dist=None, sweep=None, choch_time=None, mult=1.0)
    n = len(w)
    if n < 16:
        return out
    h, l, c = (w[k].to_numpy(dtype=float) for k in ('high', 'low', 'close'))
    tm = pd.to_datetime(w['time']).to_numpy()
    pc = np.r_[c[0], c[:-1]]
    atr_w = pd.Series(np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))).rolling(10, min_periods=5).mean().to_numpy()
    k = ICT_W_PIV
    fh = [i for i in range(k, n - k) if h[i] == h[i - k:i + k + 1].max()]
    fl = [i for i in range(k, n - k) if l[i] == l[i - k:i + k + 1].min()]
    if len(fh) < 2 or len(fl) < 2:
        return out
    hh, hl = h[fh[-1]] > h[fh[-2]], l[fl[-1]] > l[fl[-2]]
    bos_down = px < l[fl[-1]]                       # 마지막 확정 스윙 저점 아래 → 하락 BOS
    # 마지막 상승 구간(직전 스윙 저점 → 마지막 스윙 고점)의 50% 아래로 되밀림 → 그 상승 추세는 무너진 것으로 봄
    lows_before = [i for i in fl if i < fh[-1]]
    leg_lo = l[lows_before[-1]] if lows_before else l[:fh[-1] + 1].min()
    deep_retrace = px < leg_lo + 0.5 * (h[fh[-1]] - leg_lo)
    down = (not hh) or bos_down or deep_retrace
    # 전환 기준선: 마지막 스윙 고점이 낮아진 고점(LH)이면 그것, 고점에서 쉬지 않고 빠져 LH가 아직 없으면 최근 10주 최고가
    lh_idx = next((fh[j] for j in range(len(fh) - 1, 0, -1) if h[fh[j]] < h[fh[j - 1]] and fh[j] >= fh[-1]), None)
    if lh_idx is not None:
        lv, src, base_i = float(h[lh_idx]), "마지막 반등 고점(LH)", lh_idx
    elif down:
        # 마지막 스윙 고점 이후의 최저 주봉(바닥)을 찾고, 그 직전 10주 안의 최고가를 기준선으로 고정 (반등을 따라 움직이지 않음)
        top = fh[-1]
        bot = top + 1 + int(np.argmin(l[top + 1:])) if top + 1 < n else n - 1
        lo_w = max(top + 1, bot - 10)
        base_i = lo_w + int(np.argmax(h[lo_w:bot])) if bot > lo_w else top
        lv, src = float(h[base_i]), "바닥 직전 반등 고점"
    else:
        lv, src, base_i = None, None, None
    choch = None
    if lv is not None:
        out.update(level=lv, dist=lv / px - 1, level_src=src)
        j = next((i for i in range(base_i + 1, n) if c[i] > lv), None)
        if j is not None:
            choch = j
            out['choch_time'] = tm[j]
    # 주봉 스윕: 최근 W_SWEEP_N주 안에 직전 확정 스윙 저점 − 0.25 ATR 아래를 찍고, 2주 안에 그 위로 종가 회복
    sweep = None
    for t in range(n - 1, max(n - 1 - W_SWEEP_N, k), -1):
        prior = [l[i] for i in fl if i + k < t]
        if not prior or not np.isfinite(atr_w[t]):
            continue
        lv = prior[-1]
        if l[t] < lv - 0.25 * atr_w[t]:
            r = next((r for r in range(t, min(t + 2, n)) if c[r] > lv), None)
            if r is not None:
                sweep = dict(time=tm[t], level=float(lv), low=float(l[t]))
                break
    out['sweep'] = sweep
    if hh and hl and not bos_down and not deep_retrace:
        state = "W_UP"
    elif choch is not None and c[-1] > out['level'] * 0.97:
        state = "W_CHOCH"
    elif down:
        state = "W_SWEEP" if sweep else "W_DOWN"
    else:
        state = "W_RANGE"
    out['state'] = state
    out['mult'] = WEEKLY_DOWN_RISK_MULT if state == "W_DOWN" else WEEKLY_SWEEP_RISK_MULT if state == "W_SWEEP" else 1.0
    return out


def detect_box_sweep(lo, hi, op, cl, vol, atr, t):
    """
    박스권 스윕(와이코프 스프링): 봉 t 직전 BOX_MIN_N~BOX_MAX_N봉이 좁은 박스(높이 ≤ 1.5 ATR)를 이뤘고,
    봉 t가 박스 저점 아래로 내려갔다가 ① 양봉 ② 박스 몸통 상단 위에서 종가 마감 ③ 거래량 ≥ 20봉 중앙값 × 1.5
    → dict(level=박스 저점, top=박스 몸통 상단, n=박스 봉 수) / 아니면 None
    단일 봉 스윕과 달리 '며칠 동안 쌓인 박스 아래 손절 물량을 한 번에 흡수'한 모양을 잡기 위한 것 (예: BTC 2026-11-04)
    """
    if t < BOX_MAX_N + 2:
        return None
    a = atr[t] if np.isfinite(atr[t]) else np.nanmedian(atr[max(0, t - 20):t])
    if not np.isfinite(a) or a <= 0:
        return None
    best = None
    for w in range(BOX_MIN_N, BOX_MAX_N + 1):
        b_lo, b_hi = float(lo[t - w:t].min()), float(hi[t - w:t].max())
        if b_hi - b_lo > BOX_MAX_RANGE_ATR * a:
            break                                    # 더 길게 잡으면 더 넓어지므로 중단
        best = (w, b_lo, b_hi)
    if best is None:
        return None
    w, b_lo, b_hi = best
    body_top = float(np.maximum(op[t - w:t], cl[t - w:t]).max())
    vmed = float(np.nanmedian(vol[max(0, t - 20):t]))
    ok = (lo[t] < b_lo - 0.05 * a and cl[t] > op[t] and cl[t] > body_top and vmed > 0 and vol[t] >= BOX_VOL_MULT * vmed)
    return dict(level=b_lo, top=body_top, n=w) if ok else None


def ict_analysis(df, info):
    """
    df   : add_indicators 결과 (마지막 봉은 진행 중일 수 있음 → 판정은 마감 봉만)
    info : analyze_market_cycle 결과 (기존 CHoCH·셋업·레벨 재사용)
    반환 : 단계(stage)와 근거, 사다리 계산용 가격
      INVALID   스윕 저점 아래 종가 → 셋업 실패
      RETEST    CHoCH 후 돌파선 되돌림 지지 → 3차
      CHOCH     스윕(또는 바닥 셋업) 후 CHoCH 확정 → 2차
      CHOCH_EXT CHoCH 후 이미 많이 오름 → 3차 리테스트 대기
      POST      CHoCH 후 2차 시점 지남 → 3차 리테스트 대기
      PENDING   CHoCH 돌파 직후 안착 확인 중
      SWEEP     수요 구간·할인 구간에서 직전 저점을 쓸고 종가 회복 → 1차
      IN_ZONE   주봉 수요 구간 도달, 스윕 대기
      NO_ZONE   ICT 매수 맥락 없음
    """
    d = closed_bars(df)                # 진행 중인 봉만 제외 (장 마감 후·백테스트는 마지막 봉까지 사용)
    n = len(d)
    out = dict(stage="NO_ZONE", zones=[], weekly={}, range=None, sweep=None, choch=None, retest=None,
               filters={}, invalid=None, ok=False)
    if n < 60 or 'ISSL' not in d.columns:
        return out
    lo, hi, cl, op = (d[k].to_numpy(dtype=float) for k in ('low', 'high', 'close', 'open'))
    vol = d['volume'].to_numpy(dtype=float)
    issl = d['ISSL'].to_numpy(dtype=float)
    atr = d['ATR_ABS'].to_numpy(dtype=float) if 'ATR_ABS' in d.columns else np.full(n, np.nan)
    tm = pd.to_datetime(d['time']).to_numpy()
    atr_now = float(atr[-1]) if np.isfinite(atr[-1]) else float(np.nanmedian(atr[-20:]))
    px = float(cl[-1])

    # ---------- 주봉: 구간 · 레인지 · 방향 ----------
    w = to_weekly(d)
    zones, _atr_w = _weekly_zones(w)
    wk = w.tail(ICT_RANGE_W)
    rng = None
    if len(wk) >= 8:
        r_hi, r_lo = float(wk['high'].max()), float(wk['low'].min())
        if r_hi > r_lo:
            R = r_hi - r_lo
            rng = dict(hi=r_hi, lo=r_lo, eq=r_lo + R / 2, pos=(px - r_lo) / R,
                       ote_hi=r_hi - 0.62 * R, ote_lo=r_hi - 0.79 * R)
    out.update(weekly=_weekly_structure(w) if len(w) >= 8 else dict(bias="판단 불가"), range=rng, wict=weekly_ict(w, px))
    below = [z for z in zones if z['lo'] <= px + ICT_ZONE_TOL_ATR * atr_now]       # 현재가 아래(또는 걸친) 구간
    out['zones'] = sorted(below, key=lambda z: z['hi'], reverse=True)[:ICT_MAX_ZONES]
    near = [z for z in out['zones'] if z['lo'] - ICT_ZONE_TOL_ATR * atr_now <= px <= z['hi'] + ICT_ZONE_TOL_ATR * atr_now]

    def in_context(t, close_back):
        """봉 t가 (그때 이미 알려진) 수요 구간을 건드렸는가: 저가가 구간 상단 근처 아래로 내려왔고, 회복 종가가 구간 하단 근처 위
        (구간을 꼬리로 뚫고 내려갔다가 구간 안·위로 돌아온 '구간 스윕'도 포함)"""
        a = atr[t] if np.isfinite(atr[t]) else atr_now
        for z in zones:
            if z['known'] <= tm[t] and lo[t] <= z['hi'] + ICT_ZONE_TOL_ATR * a and close_back >= z['lo'] - ICT_ZONE_TOL_ATR * a:
                return z['kind']
        if ICT_DISCOUNT_SWEEP and rng and (lo[t] - rng['lo']) / (rng['hi'] - rng['lo']) < ICT_DISCOUNT_SWEEP:
            return "주봉 깊은 할인 구간"
        return None

    # ---------- 일봉 ①: 유동성 스윕 후 회복 (가장 최근 것) ----------
    # 유동성 = 그 봉 직전까지 '확정된' 스윙 저점 (좌우 2봉이 더 높았던 저점, 최근 20봉 안) 또는 직전 종가 아래의 확정 저점(ISSL)
    #   · 저점 아래로 0.25 ATR 이상 찌르고, 3봉 안에 그 저점 + 0.1 ATR 위에서 종가 회복해야 스윕으로 인정 (하락 중 잔파동 배제)
    kf = ICT_FRACTAL
    is_fl = np.zeros(n, dtype=bool)
    for i in range(kf, n - kf):
        is_fl[i] = lo[i] == lo[i - kf:i + kf + 1].min()
    sweeps = []                      # 최근 → 과거 순서로 찾은 스윕들 (손절 이력 확인용)
    t = n - 1
    t_end = max(n - 1 - ICT_SWEEP_MEM - ICT_COOLDOWN_N, ICT_LIQ_N)
    while t > t_end:
        a = atr[t] if np.isfinite(atr[t]) else atr_now
        cands = [float(lo[i]) for i in range(t - ICT_LIQ_N, t - kf) if is_fl[i]]          # t 시점에 확정된 프랙털 저점만
        if np.isfinite(issl[t - 1]) and issl[t - 1] < cl[t - 1]:
            cands.append(float(issl[t - 1]))
        hit = sorted(c_ for c_ in cands if lo[t] < c_ - 0.25 * a and c_ < cl[t - 1])     # 직전 종가가 저점 위에 있었어야 '위에서 아래로 쓸고 회복'
        lvl, rec = None, None
        for c_ in hit:                                   # 쓸린 저점 중 가장 깊은 것부터: 그 위로 3봉 안에 종가 회복하면 스윕
            rec = next((r for r in range(t, min(t + 3, n)) if cl[r] > c_ + 0.1 * a), None)
            if rec is not None:
                lvl = c_
                break
        box = None
        if rec is None and ICT_BOX_SWEEP:
            box = detect_box_sweep(lo, hi, op, cl, vol, atr, t)
            if box:
                lvl, rec = box['level'], t
        ctx = in_context(t, float(cl[rec])) if rec is not None else None
        if ctx is not None and box:
            ctx += f" · {box['n']}일 박스권 스윕"
        if ctx is None:
            t -= 1
            continue
        s_low = float(lo[t:rec + 1].min())
        rc = float(cl[rec])
        stop = min(s_low - ICT_STOP_BUF_ATR * a, rc - ICT_MIN_STOP_ATR * a, rc * (1 - ICT_MIN_STOP_PCT / 100))   # 최소 손절폭 보장
        after = cl[rec + 1:]
        k_inv = rec + 1 + int(np.argmax(after < stop)) if (after < stop).any() else None
        sweeps.append(dict(idx=t, rec=rec, level=float(lvl), low=s_low, stop=stop, ctx=ctx,
                           time=tm[t], rec_close=rc, age=n - 1 - rec, inv=k_inv,
                           vol_spike=bool(vol[t] >= 1.5 * np.nanmedian(vol[max(0, t - 20):t])) if t > 5 else False))
        t -= 1
    sweep = next((x for x in sweeps if x['idx'] >= n - 1 - ICT_SWEEP_MEM), None) if sweeps else None
    if sweep is not None:
        sweep = dict(sweep)
        if sweep['inv'] is not None:                                      # 스윕 저점(손절가) 아래 종가 → 무효화
            k = sweep['inv']
            out['invalid'] = dict(time=tm[k], age=n - 1 - k, stop=sweep['stop'])
            sweep = None
    # 손절(무효화) 이력: 지금 진행 중인 셋업 이전에 ICT_COOLDOWN_N봉 안에서 손절이 났는가
    cur_idx = sweep['idx'] if sweep else n
    inv_ages = [n - 1 - x['inv'] for x in sweeps if x['inv'] is not None and x['inv'] <= cur_idx]
    out['last_stop'] = min(inv_ages) if inv_ages else None
    out['sweep'] = sweep

    # ---------- 일봉 ②: CHoCH (스윕 이후, 또는 기존 엔진의 바닥 셋업 트리거) ----------
    smc = info.get('smc') or {}
    choch = None
    if sweep is not None:
        s0, k = sweep['idx'], ICT_FRACTAL
        fh = [i for i in range(max(k, s0 - 30), s0 - k + 1) if hi[i] == hi[i - k:i + k + 1].max()]     # 스윕 시점에 확정된 반등 고점
        lv = float(hi[fh[-1]]) if fh else float(hi[max(0, s0 - 10):s0].max())
        a = atr[s0] if np.isfinite(atr[s0]) else atr_now
        brk = [j for j in range(sweep['rec'], n) if cl[j] > lv + 0.1 * a]
        if brk:
            j = brk[0]
            since = cl[j:]
            choch = dict(idx=j, level=lv, age=n - 1 - j, bars_above=len(since), held=bool((since > lv).all()),
                         time=tm[j], src="스윕 후 CHoCH")
        sweep['choch_level'] = lv
    if choch is None and info.get('entry') in ("TRIGGER", "PENDING") and smc.get('choch') and smc.get('setup_ctx'):
        c0 = smc['choch']
        j = n - 1 - c0['age']
        choch = dict(idx=j, level=float(c0['level']), age=c0['age'], bars_above=c0['bars_above'], held=c0['held'],
                     time=tm[j] if 0 <= j < n else None, src="바닥 셋업 후 CHoCH")
    if choch is not None and not choch['held']:
        choch = None                                                          # 돌파선 아래로 되밀리면 CHoCH 무효
    out['choch'] = choch
    if sweep is not None and choch is None and px <= sweep['level']:
        out['sweep_failing'] = sweep
        sweep = None
        out['sweep'] = None

    # ---------- 일봉 ③: 돌파선 리테스트 ----------
    retest = None
    if choch and choch['bars_above'] >= CHOCH_SETTLE:
        lv, a = choch['level'], atr_now
        for t in range(n - 1, max(choch['idx'] + 1, n - 1 - ICT_RETEST_N), -1):
            if lo[t] <= lv + ICT_RETEST_ATR * a and cl[t] >= lv - ICT_RETEST_ATR * a:
                retest = dict(idx=t, time=tm[t], level=lv, age=n - 1 - t)
                break
        if retest and px < lv - ICT_RETEST_ATR * a:
            retest = None
    out['retest'] = retest

    # ---------- 보조 필터 (점수 합산이 아니라 '확인용' 체크) ----------
    win = d.tail(20)
    anyc = lambda col: bool(col in win.columns and win[col].fillna(False).astype(bool).any())
    out['filters'] = {
        "RSI 강세 다이버전스": anyc('BULL_DIV_RSI'),
        "MACD 강세 다이버전스": anyc('BULL_DIV_MACD'),
        "OBV 강세 (가격 대비 거래량 유입)": anyc('BULL_OBV'),
        "스윕 시 거래량 급증 (투매 흔적)": bool(sweep and sweep['vol_spike']),
        "일봉 저점 상승 (HL)": bool('HL_STATE' in d.columns and bool(d['HL_STATE'].iloc[-1])),
        "변동성 수축 (횡보 다지기)": anyc('CONSOLIDATING'),
        "주봉 할인 구간 (레인지 50% 아래)": bool(rng and rng['pos'] < 0.5),
    }

    # ---------- 단계 결정 ----------
    ext = bool(choch and (px - choch['level']) > CHOCH_EXT_ATR * atr_now)
    if out['invalid'] and out['invalid']['age'] <= ICT_SWEEP_N and not choch and px < out['invalid']['stop']:
        stage = "INVALID"
    elif choch and choch['bars_above'] < CHOCH_SETTLE:
        stage = "PENDING"
    elif choch and retest:
        stage = "RETEST"
    elif choch and ext:
        stage = "CHOCH_EXT"
    elif choch and choch['age'] <= CHOCH_WINDOW:
        stage = "CHOCH"
    elif choch:
        stage = "POST"
    elif sweep and sweep['age'] <= ICT_SWEEP_N and px > sweep['level']:
        stage = "SWEEP_EXT" if px > sweep['rec_close'] + ICT_SWEEP_EXT_ATR * atr_now else "SWEEP"
    elif out.get('sweep_failing') and (n - 1 - out['sweep_failing']['rec']) <= ICT_SWEEP_N and px > out['sweep_failing']['stop']:
        stage = "RECLAIM_FAIL"                                  # 스윕 후 회복했다가 다시 기준선 아래로 마감 → 재회복 대기
    elif near:
        stage = "IN_ZONE"
    else:
        stage = "NO_ZONE"
    if ICT_COOLDOWN_N > 0 and stage in ("SWEEP", "SWEEP_EXT", "CHOCH", "RETEST", "PENDING") and out.get('last_stop') is not None \
            and out['last_stop'] <= ICT_COOLDOWN_N and not (out['invalid'] and stage == "INVALID"):
        out['cooldown'] = dict(age=out['last_stop'], left=ICT_COOLDOWN_N - out['last_stop'], was=stage)
        stage = "COOLDOWN"
    liq_c = [float(lo[n - ICT_LIQ_N:n].min())] + ([float(issl[-1])] if np.isfinite(issl[-1]) and issl[-1] < px else [])
    out.update(stage=stage, near=near, ext=ext, px=px, atr=atr_now, ok=True, liq=max(liq_c))
    return out


ICT_STAGE_LABEL = {
    "SWEEP": "🟢 1차: 스윕 후 회복", "CHOCH": "🟢 2차: CHoCH 확정", "RETEST": "🟢 3차: 리테스트",
    "PENDING": "⏳ CHoCH 안착 대기", "CHOCH_EXT": "⏳ 3차 리테스트 대기", "POST": "⏳ 3차 리테스트 대기",
    "SWEEP_EXT": "⏳ 1차 되돌림 대기", "RECLAIM_FAIL": "🪤 회복 실패 · 재회복 대기", "COOLDOWN": "🧊 손절 후 휴식",
    "IN_ZONE": "🎯 수요 구간 도달", "INVALID": "🪤 무효화(스윕 실패)",
}


def _ict_stop(ict, L):
    """사다리 공통 손절가와 근거 (종목 통화)"""
    a, px = ict['atr'], ict['px']
    s, sf = ict.get('sweep'), ict.get('sweep_failing')
    if s:
        return s['stop'], "스윕 저점 − 0.25 ATR"
    if ict.get('stage') == "RECLAIM_FAIL" and sf:
        return sf['stop'], "직전 스윕 저점 − 0.25 ATR"
    if ict.get('near'):
        z = ict['near'][0]
        return z['lo'] - 0.5 * a, f"{z['kind']} 하단 − 0.5 ATR (예상)"
    if L.get('issl') and L['issl'] < px:
        return L['issl'] - ICT_STOP_BUF_ATR * a, "직전 저점 − 0.25 ATR (예상)"
    return px - 2 * a, "현재가 − 2 ATR (예상)"


# ---------- 신호 등급 (A·B·C): 구조가 맞는지에 더해 위치·확인·여유 공간까지 함께 봄 ----------
GRADE_NAMES = dict(pos="위치", seq="순서", wk="주봉", conf="확인", space="공간", stop="손절", hold="유지", flow="흐름")
GRADE_CORE = ("pos", "seq", "wk")


def ict_checks(info, ict):
    """A급 8개 조건 중 섹터 흐름을 뺀 7개. [(키, 통과 여부(None=판단 불가), 설명)]"""
    L = info.get('levels') or {}
    px, a = ict['px'], ict['atr']
    s = ict.get('sweep')
    rg = ict.get('range')
    wst = (ict.get('wict') or {}).get('state', "W_NA")
    stop, _src = _ict_stop(ict, L)
    out = []
    if rg:
        base = s['low'] if s else px
        pos = (base - rg['lo']) / (rg['hi'] - rg['lo'])
        in_zone = bool(s and s.get('ctx')) or bool(ict.get('near'))
        out.append(("pos", bool(pos < GRADE_RULES['pos'] and in_zone),
                    f"{'스윕 저점' if s else '현재가'} 레인지 {pos * 100:.0f}%" + (" · 수요 구간" if in_zone else " · 수요 구간 밖")))
    else:
        out.append(("pos", None, "레인지 계산 불가"))
    out.append(("seq", bool(s), "1차 스윕부터 시작" if s else "스윕 없이 시작 (1차 없음)"))
    out.append(("wk", wst in ("W_UP", "W_CHOCH", "W_SWEEP"), W_STATE_META.get(wst, W_STATE_META["W_NA"])['short']))
    n_ok = sum(bool(x) for x in (ict.get('filters') or {}).values())
    out.append(("conf", n_ok >= GRADE_RULES['filters'], f"보조 필터 {n_ok}/7"))
    risk = px - stop
    lv = [v for _lab, v in (L.get('resistances') or []) if v is not None and np.isfinite(v)]
    lv += [x for x in (L.get('ibsl'), (ict.get('wict') or {}).get('level'), (rg or {}).get('hi')) if x]
    above = [v for v in lv if v > px + 0.2 * a]
    if risk <= 0:
        out.append(("space", False, "손절가가 현재가 위"))
    elif not above:
        out.append(("space", True, "위쪽 저항 없음"))
    else:
        r_mult = (min(above) - px) / risk
        out.append(("space", r_mult >= GRADE_RULES['space_r'], f"첫 저항까지 손절폭의 {r_mult:.1f}배"))
    sp = risk / px * 100 if px else 0
    out.append(("stop", 0 < sp <= GRADE_RULES['stop_pct'], f"손절폭 {sp:.1f}%"))
    stg = ict.get('stage')
    if stg == "SWEEP":
        out.append(("hold", s['age'] >= 1, "다음 날 회복선 유지 확인" if s['age'] >= 1 else "오늘 막 회복 (내일 유지 확인 필요)"))
    elif stg in ("CHOCH", "RETEST"):
        out.append(("hold", True, "안착·지지 확인"))
    else:
        out.append(("hold", None, "-"))
    return out


def grade_from(checks):
    """체크 결과 → (등급, 빠진 조건 이름들). A: 핵심 3개(위치·순서·주봉) 통과 + 나머지 실패 1개 이하
    C: 핵심 2개 이상 실패 또는 전체 4개 이상 실패 · 그 외 B (판단 불가 항목은 계산에서 뺌)"""
    fails = [k for k, ok, _ in checks if ok is False]
    core_f = [k for k in fails if k in GRADE_CORE]
    if not core_f and len(fails) <= 1:
        g = "A"
    elif len(core_f) >= 2 or len(fails) >= 4:
        g = "C"
    else:
        g = "B"
    return g, [GRADE_NAMES[k] for k in fails]


def _disp_fmt(rate, curr):
    """결론 문장의 가격을 화면 통화(원)로 표시"""
    if not rate or rate == 1.0:
        return _fmt_price
    small = curr * rate < 1000
    return lambda x: _won(x * rate, small)


def ict_verdict(info, ict, plan_trig=None, fmt=None, flow_ok=None):
    """ICT 단계를 우선으로 한 결론 + 신호 등급. ICT 맥락이 없으면 기존 판정을 쓰되 🟢는 내지 않음 (ICT가 메인).
    fmt: 가격 표시 함수(화면 통화) · flow_ok: 섹터 자금 흐름 상위 여부(스크리너에서만, 없으면 판단 불가)"""
    F = fmt or _fmt_price
    stg = ict.get('stage') if ict else "NO_ZONE"
    wi = (ict or {}).get('wict') or {}
    wst = wi.get('state', "W_NA")
    blocked = wst == "W_DOWN" and WEEKLY_DOWN_RISK_MULT <= 0

    def v(kind, tranche, *reasons, trigger=None, **extra):
        rs = list(reasons)
        if kind == "BUY" and wst == "W_DOWN":
            rs.append(f"⚠️ 주봉은 아직 하락 추세(주봉 CHoCH 전)라 단기 반등일 수 있습니다 → 리스크 ×{WEEKLY_DOWN_RISK_MULT:g}"
                      + (f" · 주봉 전환 기준선 {F(wi['level'])} ({wi['dist'] * 100:+.1f}%)" if wi.get('level') else ""))
        elif kind == "BUY" and wst == "W_SWEEP":
            rs.append(f"주봉 저점 스윕 후 회복(전환 초기 신호) → 리스크 ×{WEEKLY_SWEEP_RISK_MULT:g}")
        out = dict(kind=kind, tranche=tranche, reasons=rs, trigger=trigger, grade=None, checks=None, missing=[])
        out.update(extra)
        return out

    def graded(res):
        """BUY 결론에 등급을 매겨 A는 그대로, B는 조건부(리스크 절반), C는 매수 보류로 바꿈"""
        chk = ict_checks(info, ict) + [("flow", flow_ok, "섹터 자금 흐름 상위" if flow_ok else ("섹터 흐름 하위" if flow_ok is False else "스크리너에서 확인"))]
        g, miss = grade_from(chk)
        res.update(grade=g, checks=chk, missing=miss)
        if not GRADE_ACTIVE:
            res['grade_ref'] = True
            res['reasons'].append(f"📋 참고 등급 {g}" + (f" (빠진 조건: {', '.join(miss)})" if miss else "")
                                  + " — 검증 결과 등급이 성과를 가르지 못해 매수 판단에는 쓰지 않습니다.")
            return res
        if g == "A":
            res['reasons'].insert(0, "🅰️ A급 신호: 위치·순서·주봉이 모두 맞고 확인 조건도 충분합니다.")
        elif g == "B":
            res['reasons'].insert(0, f"🟡 B급(조건부): 빠진 조건 — {', '.join(miss)} → 리스크를 ×{GRADE_B_MULT:g}로 줄여 진입하거나, 조건이 채워질 때까지 기다립니다.")
        else:
            res.update(kind="WAIT", tranche=None)
            res['reasons'] = [f"C급: 구조(ICT 단계)는 맞지만 조건이 부족합니다 — 빠진 조건: {', '.join(miss)}",
                              "이 신호로는 사지 않습니다. 다음 단계(CHoCH 돌파 등)나 더 좋은 자리를 기다립니다."]
        return res

    if stg in ("SWEEP", "CHOCH", "RETEST") and blocked:
        return v("NO", None, "일봉 ICT 매수 조건은 나왔지만 주봉이 하락 추세(CHoCH 전)라 설정상 매수를 차단합니다.",
                 "WEEKLY_DOWN_RISK_MULT 값을 0보다 크게 바꾸면 리스크를 줄여 매수할 수 있습니다.")
    if stg == "COOLDOWN":
        cd = ict['cooldown']
        return v("WAIT", None, f"최근 {cd['age']}봉 전에 이 종목에서 손절(스윕 저점 이탈)이 났습니다 — 지금 신호({ICT_STAGE_LABEL.get(cd['was'], cd['was'])})는 건너뜁니다.",
                 f"앞으로 {cd['left']}봉 동안은 새로 사지 않습니다. 검증 결과 손절 직후 다시 들어간 매수는 85% 이상 다시 손절됐습니다.")
    if stg == "INVALID":
        return v("NO", None, "스윕 저점 아래로 종가가 내려가 바닥 시나리오가 무효가 됐습니다.",
                 "이 셋업으로 산 물량은 전량 정리하고, 새 스윕·구조가 나올 때까지 기다립니다.")
    if stg == "SWEEP":
        s = ict['sweep']
        n_ok = sum(bool(x) for x in (ict.get('filters') or {}).values())
        if ICT_WEAK_CONFIRM and s['age'] == 0 and wst == "W_DOWN" and n_ok <= 2:
            reclaim = s['level'] + 0.1 * ict['atr']
            return v("WAIT", None, f"{s['ctx']}에서 직전 저점({F(s['level'])})을 쓸고 오늘 종가로 회복했습니다.",
                     f"주봉이 하락 추세이고 확인 신호가 약해(보조 필터 {n_ok}개) 하루 더 확인합니다 — "
                     f"다음 거래일 종가가 {F(reclaim)} 위에서 유지되면 🟢 1차 매수로 바뀝니다.",
                     trigger=reclaim, confirm=reclaim)
        return graded(v("BUY", 1, f"{s['ctx']}에서 직전 저점({F(s['level'])})을 쓸고 종가로 회복했습니다 — 발목(1차) 매수 자리입니다.",
                        ("정한 수량을 한 번에 사고(추가 매수 없음), 체결 즉시 손절가에 스탑 주문을 걸어 두세요." if V11_FIRST_ONLY else
                         "아래 사다리의 1차(30%)를 사고, 체결 즉시 무효화 손절가에 스탑 주문을 걸어 두세요.")))
    if stg == "SWEEP_EXT":
        s = ict['sweep']
        up = (ict['px'] / s['rec_close'] - 1) * 100
        return v("WAIT", None, f"{_tdate(s['time'])} 1차 신호(종가 {F(s['rec_close'])}) 이후 이미 {up:+.1f}% 올라 지금 사면 추격입니다.",
                 f"1차 신호 가격 {F(s['rec_close'])} 근처로 되돌리면 1차를 삽니다. 손절가는 그대로입니다.", trigger=s['rec_close'])
    if stg == "RECLAIM_FAIL":
        sf = ict['sweep_failing']
        reclaim = sf['level'] + 0.1 * ict['atr']
        return v("WAIT", None, f"{_tdate(sf['time'])}에 기준선 {F(sf['level'])}을 쓸고 회복했지만, 이후 종가가 다시 그 아래로 내려갔습니다 (회복 실패).",
                 f"종가가 {F(reclaim)} 위로 다시 올라오면 1차가 재성립합니다. 종가가 {F(sf['stop'])} 아래면 이 시나리오는 무효입니다.",
                 trigger=reclaim)
    if V11_FIRST_ONLY and stg in ("CHOCH", "RETEST", "PENDING", "CHOCH_EXT", "POST"):
        lv = (ict.get('choch') or {}).get('level')
        what = {"CHOCH": "직전 반등 고점을 돌파·안착한 2차 자리", "RETEST": "돌파선 되돌림 후 지지하는 3차 자리",
                "PENDING": "반등 고점 돌파 후 안착을 확인하는 중", "CHOCH_EXT": "반등 고점 돌파 후 이미 오른 자리",
                "POST": "반등 고점 돌파 후 이미 오른 자리"}[stg]
        return v("WAIT", None, f"바닥 신호(1차) 이후 {what}입니다" + (f" (돌파선 {F(lv)})." if lv else "."),
                 "v1.1 규칙은 1차에만 사고 추가 매수는 하지 않습니다 — 1차를 이미 샀다면 손절 조건주문을 유지하며 관리하고, "
                 "안 샀다면 새로 사지 않고 다음 1차 신호를 기다립니다.", trigger=None, late_stage=stg)
    if stg == "CHOCH":
        return graded(v("BUY", 2, f"{ict['choch']['src']}: 직전 반등 고점({F(ict['choch']['level'])})을 돌파·안착했습니다 — 2차 진입 자리입니다.",
                        "1차를 이미 샀다면 2차(30%)를 추가하고, 못 샀다면 2차만 삽니다. 손절가는 그대로 둡니다."))
    if stg == "RETEST":
        return graded(v("BUY", 3, f"CHoCH 후 돌파선({F(ict['retest']['level'])})까지 되돌림 후 지지 중입니다 — 3차 진입 자리입니다.",
                        "3차(40%)를 추가합니다. 이후에는 더 사지 않고 매도 규칙(추세 추종 A)으로 관리합니다."))
    if stg == "PENDING":
        return v("WAIT", None, "스윕 후 돌파가 나왔지만 종가 안착(2봉) 확인 중입니다.", "안착이 확인되면 2차 매수로 바뀝니다. 미리 사지 마세요.",
                 trigger=ict['choch']['level'])
    if stg in ("CHOCH_EXT", "POST"):
        lv = ict['choch']['level']
        return v("WAIT", None, "CHoCH 이후 이미 올라가 지금 사면 추격입니다.",
                 f"돌파선({F(lv)}) 근처로 되돌림이 오면 3차(40%)를 삽니다.", trigger=lv)
    if stg == "IN_ZONE":
        z = ict['near'][0]
        return v("WAIT", None, f"{z['kind']}({F(z['lo'])}~{F(z['hi'])})에 도달했습니다 — 관심 종목입니다.",
                 "아직 사지 않습니다. 직전 저점을 아래로 쓸고 종가가 다시 올라오면(스윕 후 회복) 1차 매수 신호가 나옵니다.")
    base = action_verdict(info, plan_trig)
    if base['kind'] == "BUY":
        base = dict(kind="WAIT", tranche=None, trigger=base.get('trigger'),
                    reasons=["돌파는 확정됐지만 ICT 매수 맥락(수요 구간·할인 구간에서의 스윕)이 없습니다.",
                             "이 전략에서는 사지 않고 관망합니다."])
    elif base['kind'] == "NO" and info.get('entry') != "BLOCKED":
        ib = (info.get('levels') or {}).get('ibsl')
        base = dict(kind="WAIT", tranche=None, trigger=ib,
                    reasons=["지금은 ICT 매수 자리(주봉 수요 구간에서의 스윕 후 회복)가 아닙니다 — 관망합니다.",
                             "참고(국면 엔진): " + base['reasons'][0]]
                            + ([f"다음 확인: 종가가 직전 반등 고점 {F(ib)} 위로 올라서는지 (하락 구조 반전)"] if ib else []))
    base.setdefault('tranche', None)
    base.setdefault('grade', None)
    base.setdefault('missing', [])
    return base


def ict_ladder(info, ict, equity, rate=1.0, qty_dec=0, grade=None):
    """
    3단 분할 매수 사다리 (1회 계획): 1차 30% 스윕 후 회복 · 2차 30% CHoCH 확정 · 3차 40% 돌파선 리테스트
      손절  : 스윕 저점 − 0.25 ATR (스윕 전이면 직전 저점 또는 수요 구간 하단 기준 예상값) — 모든 차수 공통
      총액  : 세 차수가 모두 체결된 뒤 손절되면 총자산 × 1% × (200일선 하락 시 0.5) × (보조 필터 2개 미만 0.75)만 잃도록 역산
      규칙  : 지난 단계는 건너뛰고(남은 차수로 몰아 사지 않음), 손절가 아래에서는 추가 매수 금지
    가격은 표시 통화(원) 기준으로 반환.
    """
    if not ict or not ict.get('ok'):
        return None
    if ict.get('stage') == "INVALID":
        return dict(err="스윕 저점이 깨져 이 셋업은 무효가 됐습니다. 보유 물량은 정리하고, 새 스윕이 나올 때까지 사다리를 만들지 않습니다.",
                    sl=None, stop_src="-")
    if ict.get('stage') == "NO_ZONE":
        return dict(err="지금은 ICT 매수 맥락(주봉 수요 구간 근처)이 아니라 사다리를 만들지 않습니다. "
                        "가격이 주봉 수요 구간까지 내려오면 1차 예약 가격과 손절가가 계산됩니다.", sl=None, stop_src="-")
    L, smc = info['levels'], info.get('smc') or {}
    a = ict['atr']
    px = ict['px']
    stg = ict['stage']
    s, ch, rt = ict.get('sweep'), ict.get('choch'), ict.get('retest')

    # 손절
    stop, stop_src = _ict_stop(ict, L)
    sf = ict.get('sweep_failing') if stg == "RECLAIM_FAIL" else None

    # 차수별 가격 · 상태 · 짧은 조건 문구 (cond: 화면 카드용)
    if s and stg == "SWEEP_EXT":
        e1, st1, c1 = s['rec_close'], "대기: 1차 신호 가격까지 되돌림 시 (지정가)", "이 가격까지 되돌림 시"
    elif s:
        e1, st1, c1 = (px, "지금", "지금") if stg == "SWEEP" else (s['rec_close'], "지남", "지남")
    elif sf:
        e1, st1, c1 = sf['level'] + 0.1 * a, "대기: 종가가 이 가격 위로 다시 올라오면 (재회복)", "종가가 이 위로 재회복 시"
    else:
        liq = ict.get('liq')
        lvl = liq if (liq and liq > stop) else px
        e1, st1, c1 = lvl, "대기: 이 가격 아래로 쓸고 내려갔다가 종가로 다시 회복 시 (스윕 후 회복)", "아래로 쓸고 종가 회복 시"
    src = s or sf
    ch_known = False
    if src and not ch:
        brk0 = src.get('choch_level')
        if brk0 and brk0 > e1:
            e2, st2, c2 = brk0 + 0.1 * a, "대기: 종가가 이 가격 위로 돌파·안착 시 (CHoCH)", "종가 돌파 후 2일 안착 시"
            e3, st3, c3 = brk0, "대기: CHoCH 후 돌파선까지 되돌림 시", "돌파 후 되돌림 지지 시"
            ch_known = True
    if ch:
        brk = ch['level']
        if stg == "CHOCH":
            e2, st2, c2 = px, "지금", "지금"
        elif stg == "PENDING":
            e2, st2, c2 = max(px, brk), "대기: 종가 안착(2봉) 확인 후", "안착 확인 후"
        else:
            e2, st2, c2 = brk, "지남", "지남"
        e3 = brk
        st3, c3 = ("지금", "지금") if stg == "RETEST" else ("대기: 돌파선까지 되돌림 후 지지 시 (지정가)", "되돌림 후 지지 시")
    elif not ch_known:
        # 스윕 전: CHoCH 기준선은 스윕이 나와야 정해짐 → 1차 가격 + ATR로 '예상'만 표시
        e2, st2, c2 = e1 + 1.5 * a, "예상: 스윕 후 반등 고점 돌파 시 (스윕 후 재계산)", "스윕 후 재계산"
        e3, st3, c3 = e1 + 1.0 * a, "예상: CHoCH 후 되돌림 시 (스윕 후 재계산)", "스윕 후 재계산"
    if e3 > e2:
        e3 = e2

    wi = ict.get('wict') or {}
    mult, notes = 1.0, []
    if wi.get('mult', 1.0) < 1.0:
        mult *= max(wi['mult'], 0.0)
        notes.append(f"주봉 {W_STATE_META[wi['state']]['short']} ×{wi['mult']:g}")
    n_ok = sum(bool(x) for x in ict['filters'].values())
    if n_ok < 2:
        mult *= ICT_WEAK_FILTER_MULT
        notes.append(f"보조 필터 {n_ok}개 ×{ICT_WEAK_FILTER_MULT:g}")
    if grade == "B":
        mult *= GRADE_B_MULT
        notes.append(f"B급 ×{GRADE_B_MULT:g}")
    risk_eff = RISK_PER_TRADE * mult

    P = [e1 * rate, e2 * rate, e3 * rate]
    SL = stop * rate
    if risk_eff <= 0:
        return dict(err="설정상 주봉 하락 추세에서는 매수하지 않습니다 (WEEKLY_DOWN_RISK_MULT = 0).", sl=SL, stop_src=stop_src)
    stats = [st1, st2, st3]
    bad = [i + 1 for i, p in enumerate(P) if p <= SL]
    if any(stats[k - 1] == "지금" for k in bad) or len(bad) == 3:
        return dict(err=f"{', '.join(map(str, bad))}차 가격이 손절가보다 낮거나 같아 사다리를 만들 수 없습니다.", sl=SL, stop_src=stop_src)
    for k in bad:                                   # 예약 차수만 손절가 아래 → 그 차수는 생략
        stats[k - 1] = "생략: 손절가 아래 가격"
        P[k - 1] = SL * 1.0001
    st1, st2, st3 = stats
    loss = [(p * (1 + SPLIT_COST) - SL * (1 - SPLIT_COST)) / p for p in P]
    R = equity * risk_eff / 100
    amts = [R * wt / lf for wt, lf in zip(ICT_LADDER, loss)]               # 차수별 금액 = (손실 한도 × 배분) ÷ 손절까지 손실률
    cap = equity * MAX_POSITION_PCT / 100
    capped = sum(amts) > cap
    if capped:
        amts = [x * cap / sum(amts) for x in amts]
    rows, cum_loss = [], 0.0
    for k, (p, wt, lf, stt, cnd, amt0) in enumerate(zip(P, ICT_LADDER, loss, (st1, st2, st3), (c1, c2, c3), amts), start=1):
        q = _qty_floor(amt0 / p, qty_dec)
        amt = q * p
        live = stt != "지남" and not stt.startswith("생략")
        if live:
            cum_loss += amt * lf
        rows.append(dict(n=k, weight=wt, price=p, qty=q, amount=amt, status=stt, cond=cnd, live=live,
                         cum_loss=cum_loss, cum_loss_pct=cum_loss / equity * 100))
    v11_mode = SIZE_MODE == "v11"
    if v11_mode:                                    # v1.1: 1차에 한 번에 · 수량 = 총자산 × 1회 손실 % ÷ 1주 손실 · 2·3차는 사지 않음
        R1 = equity * RISK_PER_TRADE / 100
        capped, cum_loss = False, 0.0
        for r, lf in zip(rows, loss):
            if r['n'] == 1:
                per = r['price'] * lf                                       # 1주 손실 (수수료·슬리피지 포함)
                q = _qty_floor(R1 / per, qty_dec) if per > 0 else 0
                if r['price'] > 0 and q * r['price'] > equity:              # 총자산보다 많이 사지 않음
                    q, capped = _qty_floor(equity / r['price'], qty_dec), True
                r.update(qty=q, amount=q * r['price'], weight=1.0, per_loss=per)
                if r['live']:
                    cum_loss += r['amount'] * lf
            else:
                r.update(qty=0, amount=0.0, live=False, status="사지 않음 (v1.1: 추가 매수 없음)", cond="추가 매수 없음")
            r['cum_loss'] = cum_loss
            r['cum_loss_pct'] = cum_loss / equity * 100 if equity else float('nan')
        r1_ = rows[0]
    shares_mode = SIZE_MODE == "shares"
    if shares_mode:                                 # 주 단위: 가격·손절은 그대로, 수량만 '차수마다 정한 주식 수' (계좌 크기와 무관)
        capped, cum_loss = False, 0.0
        for r, lf in zip(rows, loss):
            if r['live']:
                q = float(SHARES_PER_TRANCHE[r['n'] - 1])
                r.update(qty=q, amount=q * r['price'])
                cum_loss += r['amount'] * lf
            r['cum_loss'] = cum_loss
            r['cum_loss_pct'] = cum_loss / equity * 100 if equity else float('nan')
    # 소액 계좌 · 고가주: 나눠 사면 모든 차수가 0주 → 손실 한도 전체를 한 차수에 몰아 1회 진입 (가능할 때만)
    single = None
    live_rows = [r for r in rows if r['live']]
    if not shares_mode and not v11_mode and qty_dec == 0 and live_rows and all(r['qty'] == 0 for r in live_rows):
        tgt = next((r for r in live_rows if r['status'] == "지금"), None) or next((r for r in live_rows if r['status'].startswith("대기")), None)
        if tgt:
            lf = loss[tgt['n'] - 1]
            q = _qty_floor(min(R / lf, cap) / tgt['price'], 0)
            if q >= 1:
                for r in rows:
                    if r is tgt:
                        r.update(qty=q, amount=q * r['price'], weight=1.0)
                        r['cum_loss'] = r['amount'] * lf
                        r['cum_loss_pct'] = r['cum_loss'] / equity * 100
                    elif r['live']:
                        r.update(qty=0, amount=0.0, status="생략: 소액 계좌 단일 진입", live=False)
                single = tgt['n']
    # 1주만 사도 손실 한도를 넘는 경우 (소수점 매수 불가 · 고가주 · 넓은 손절): 한도를 넘겨 1주 사지 말고 건너뛰도록 안내
    over1 = None
    if v11_mode and r1_['live'] and r1_['qty'] == 0:
        one = r1_.get('per_loss', r1_['price'] * loss[0])
        over1 = dict(n=1, loss=one, pct=(one / equity * 100) if equity else float('nan'), limit=equity * RISK_PER_TRADE / 100)
    if not shares_mode and not v11_mode and single is None and live_rows and all(r['qty'] == 0 for r in live_rows):
        tg2 = (next((r for r in live_rows if r['status'] == "지금"), None)
               or next((r for r in live_rows if r['status'].startswith("대기")), None) or live_rows[0])
        one = tg2['price'] * loss[tg2['n'] - 1]
        over1 = dict(n=tg2['n'], loss=one, pct=(one / equity * 100) if equity else float('nan'), limit=R)
    now = next((r for r in rows if r['status'] == "지금"), None)
    total = sum(r['amount'] for r in rows if r['live'])                    # 실제 체결 수량 기준 (지난 차수 제외)
    plan_loss = sum(r['amount'] * lf for r, lf in zip(rows, loss) if r['live'])
    return dict(err=None, rows=rows, sl=SL, sl_pct=(SL / (px * rate) - 1) * 100, stop_src=stop_src, total=total,
                risk_eff=risk_eff, notes=notes, capped=capped, now=now, filters_ok=n_ok, single=single, over1=over1,
                shares=shares_mode, v11=v11_mode, plan_loss=plan_loss, plan_loss_pct=(plan_loss / equity * 100) if equity else float('nan'),
                ref_px=px * rate, cap_px=px * rate * (1 + OPEN_CAP_PCT / 100))



# ==========================================
# ICT 화면 구성: 결론 배너 · ICT 분석 상자 · 3단 사다리 주문표
# ==========================================
def _tdate(t):
    try:
        return pd.Timestamp(t).strftime("%Y-%m-%d")
    except Exception:
        return "-"


GRADE_STYLE = {"A": dict(title="🟢 A급 매수", bg="#2e7d32"), "B": dict(title="🟡 B급 조건부 매수", bg="#8d6e00")}


def render_ict_banner(v, lad, info, ict, curr, rate, qty_dec, equity, basis=None, premium=None):
    sty = VERDICT_STYLE[v['kind']]
    title, bg = sty['title'], sty['bg']
    if v['kind'] == "BUY" and v.get('grade') in GRADE_STYLE and GRADE_ACTIVE:
        title, bg = GRADE_STYLE[v['grade']]['title'], GRADE_STYLE[v['grade']]['bg']
    elif v.get('grade') == "C" and GRADE_ACTIVE:
        title = "⏳ C급 신호 · 매수 보류"
    elif v.get('earn_wait'):
        title = f"📅 실적 후 판단 — 실적 발표 D-{v.get('earn_d')}"
    elif v.get('confirm'):
        title = "⏳ 확인 대기 — 내일 종가로 1차 확정"
    if v['kind'] == "BUY" and v.get('tranche'):
        title += f" — {v['tranche']}차"
    basis_html = f'<div style="font-size:13px;opacity:.85;margin-top:8px">🕒 기준 봉: {basis["label"]}</div>' if basis and basis.get('label') else ""
    st.markdown(
        f"""<div style="background:{bg};color:#fff;padding:16px 20px;border-radius:12px;margin:2px 0 10px 0">
<div style="font-size:28px;font-weight:800;line-height:1.25">{title}</div>
<div style="font-size:15px;opacity:.95;margin-top:6px">{'<br>'.join(v['reasons'])}</div>{basis_html}</div>""",
        unsafe_allow_html=True)
    if basis and basis.get('stale'):
        st.warning("장이 끝났는데 오늘 봉이 아직 데이터에 없습니다 (데이터 지연). 휴장일이 아니라면 잠시 뒤 새로고침하세요 — 지금 판정은 직전 거래일 기준입니다.")
    if v.get('checks'):
        mk = lambda ok: "✅" if ok else ("❌" if ok is False else "⬜")
        st.caption(("등급 체크: " if GRADE_ACTIVE else "참고 등급 체크 (매수 판단에 미사용): ") + " · ".join(f"{mk(ok)} {GRADE_NAMES[k]}({d})" for k, ok, d in v['checks']))
    small = curr * rate < 1000
    m1, m2, m3, m4 = st.columns(4)
    ok = lad is not None and not lad.get('err')
    if v['kind'] == "BUY" and ok and lad.get('now'):
        r = lad['now']
        m1.metric(f"① 지금 {r['n']}차 매수", _wu(r['price'], rate, small), _qty_txt(r['qty'], qty_dec), delta_color="off")
        m2.metric("② 공통 손절가 (무효화)", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
        m3.metric("③ 이번 매수 금액", _won(r['amount']), f"총자산의 {r['amount'] / equity * 100:.1f}%", delta_color="off")
        if lad.get('v11'):
            m4.metric("④ 손절 시 손실", _won(r['cum_loss']), f"총자산의 {r['cum_loss_pct']:.2f}% · 추가 매수 없음", delta_color="off")
        else:
            left = [x for x in lad['rows'] if x['n'] > r['n']]
            m4.metric("④ 남은 차수", f"{len(left)}개" if left else "없음", " · ".join(f"{x['n']}차 {_won(x['price'], small)}" for x in left) or None,
                      delta_color="off")
    elif v.get('earn_wait') and ok and lad.get('now'):
        r = lad['now']
        m1.metric("① 실적 발표까지", f"D-{v.get('earn_d')}", "발표 전에는 사지 않음", delta_color="off")
        m2.metric("② 발표 후 확인할 가격", _wu(r['price'], rate, small), f"{r['n']}차 · 종가로 신호 유지 확인", delta_color="off")
        m3.metric("③ 공통 손절가", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
        m4.metric("④ 지금 권장 비중", "0%")
    elif v.get('confirm') and ok:
        r1 = lad['rows'][0]
        m1.metric("① 내일 확인할 것", f"종가 {_wu(v['confirm'] * rate, rate, small)} 위", "유지되면 1차 확정", delta_color="off")
        m2.metric("② 그때 1차 매수", _wu(r1['price'], rate, small), _qty_txt(r1['qty'], qty_dec), delta_color="off")
        m3.metric("③ 공통 손절가", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
        m4.metric("④ 지금 권장 비중", "0%")
    elif v.get('late_stage') and ok:
        m1.metric("① 지금 할 일", "새로 사지 않음", "1차를 샀다면 손절 관리만", delta_color="off")
        m2.metric("② 이 셋업의 손절가", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
        m3.metric("③ 이 단계", ICT_STAGE_LABEL.get(v['late_stage'], v['late_stage']))
        m4.metric("④ 지금 권장 비중", "0%")
    elif v['kind'] == "WAIT" and ok:
        nxt = next((x for x in lad['rows'] if x['status'].startswith("대기")), None)
        names = {1: "스윕 후 회복", 2: "CHoCH 돌파", 3: "리테스트"}
        m1.metric("① 다음 매수", f"{nxt['n']}차 · {names[nxt['n']]}" if nxt else "-", None)
        m2.metric("② 기준 가격", _wu(nxt['price'], rate, small) if nxt else "-", (nxt.get('cond') if nxt else None), delta_color="off")
        m3.metric("③ 예상 손절가", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
        m4.metric("④ 그때 수량 · 지금 비중", _qty_txt(nxt['qty'], qty_dec) if nxt else "-", "지금은 0%", delta_color="off")
    else:
        rg = (ict or {}).get('range') or {}
        L = info.get('levels') or {}
        m1.metric("① 지금 권장 비중", "0%")
        wi = (ict or {}).get('wict') or {}
        wm = W_STATE_META.get(wi.get('state', "W_NA"))
        m2.metric("② 주봉 추세", f"{wm['icon']} {wm['short']}",
                  (f"전환 기준선까지 {wi['dist'] * 100:+.1f}%" if (wi.get('dist') is not None and wi.get('state') in ("W_DOWN", "W_SWEEP"))
                   else (f"레인지 {rg['pos'] * 100:.0f}%" if rg else None)), delta_color="off")
        m3.metric("③ 직전 저점 (ISSL)", _won(L['issl'] * rate, small) if L.get('issl') else "N/A")
        z = (ict or {}).get('zones') or []
        m4.metric("④ 가장 가까운 수요 구간", f"{_won(z[0]['lo'] * rate, small)}~" if z else "없음",
                  f"현재가 대비 {(z[0]['hi'] / curr - 1) * 100:+.1f}%" if z else None, delta_color="off")
    if premium and ok and premium.get('prem') is not None:
        p = premium['prem']
        live = [x for x in lad['rows'] if x['live']]
        st.caption(f"🇰🇷 업비트에서 주문할 때 (김프 {p * 100:+.2f}% 반영): "
                   + " · ".join(f"{x['n']}차 ≈ {_won(x['price'] * (1 + p), small)}" for x in live)
                   + f" · 손절 ≈ {_won(lad['sl'] * (1 + p), small)}  (앱 가격은 해외 USDT 시세 × 환율)")
    st.caption("⚠️ 수요 구간·할인 구간·3박자는 **관심 종목 기준**입니다. 실제 매수는 결론이 **🟢 매수**(스윕 후 회복 = 1차)일 때만, 정한 수량을 한 번에 사세요. "
               + ("B급은 리스크를 절반으로 줄인 조건부 매수, C급은 매수하지 않습니다." if GRADE_ACTIVE else
                  f"손절폭은 최소 {ICT_MIN_STOP_PCT:g}%(또는 {ICT_MIN_STOP_ATR:g} ATR)입니다."
                  + (f" 손절 후 {ICT_COOLDOWN_N}봉은 쉽니다." if ICT_COOLDOWN_N > 0 else "")))


def render_ict_box(ict, info, rate):
    if not ict or not ict.get('ok'):
        st.caption("ICT 분석에 필요한 데이터(일봉 60봉 이상)가 부족합니다.")
        return
    small = ict['px'] * rate < 1000
    W = lambda x: _won(x * rate, small) if x is not None else "-"
    mk = lambda ok: "✅" if ok else "⬜"
    with st.container(border=True):
        st.markdown("##### 🧭 ICT 분석 (주봉 구간 → 일봉 진입)")
        wk, rg = ict['weekly'], ict['range']
        wi = ict.get('wict') or {}
        wm = W_STATE_META.get(wi.get('state', "W_NA"))
        line = f"- **주봉 추세 판정**: {wm['icon']} **{wm['label']}**"
        if wi.get('level'):
            line += (f" · 주봉 CHoCH 기준선({wi.get('level_src', '마지막 반등 고점')}) {W(wi['level'])} (현재가 대비 {wi['dist'] * 100:+.1f}%)"
                     + (f" · {_tdate(wi['choch_time'])} 돌파" if wi.get('choch_time') is not None and wi['state'] == "W_CHOCH" else ""))
        if wi.get('sweep'):
            sw = wi['sweep']
            line += f" · {_tdate(sw['time'])} 주봉 저점 {W(sw['level'])} 아래 {W(sw['low'])}까지 스윕 후 회복"
        st.markdown(line)
        st.caption("참고: 주봉이 하락 추세(CHoCH 전)면 일봉 반등이 단기 반등일 수 있습니다. "
                   + ("v1.1 수량은 주봉 상태와 관계없이 1회 손실 % 기준으로 같게 계산합니다." if SIZE_MODE == "v11" else
                      f"사다리 리스크를 ×{WEEKLY_DOWN_RISK_MULT:g}, 주봉 스윕 후 회복이면 ×{WEEKLY_SWEEP_RISK_MULT:g}로 줄입니다."))
        st.markdown(f"- **주봉 스윙 구조**: {wk.get('bias', '판단 불가')}"
                    + (f" · 고점 {'상승(HH)' if wk.get('hh') else '하락(LH)'} · 저점 {'상승(HL)' if wk.get('hl') else '하락(LL)'}" if wk.get('hh') is not None else ""))
        if rg:
            zone_txt = "OTE(62~79% 되돌림)" if rg['ote_lo'] <= ict['px'] <= rg['ote_hi'] else ("할인 구간" if rg['pos'] < 0.5 else "프리미엄 구간")
            st.markdown(f"- **딜링 레인지 (최근 {ICT_RANGE_W}주)**: {W(rg['lo'])} ~ {W(rg['hi'])} · 중간값 {W(rg['eq'])} · "
                        f"현재 위치 **{rg['pos'] * 100:.0f}% ({zone_txt})** · OTE {W(rg['ote_lo'])}~{W(rg['ote_hi'])}")
        if ict['zones']:
            st.markdown("- **주봉 수요 구간 (현재가 아래)**")
            for z in ict['zones']:
                tag = " ← 도달" if z in ict.get('near', []) else ""
                st.markdown(f"    - {z['kind']} {W(z['lo'])}~{W(z['hi'])} (현재가 대비 {(z['hi'] / ict['px'] - 1) * 100:+.1f}%, {_tdate(z['t'])}){tag}")
        else:
            st.markdown("- **주봉 수요 구간**: 현재가 아래에 유효한 구간이 없습니다 (불러온 기간 기준).")
        s, ch, rt, inv = ict['sweep'], ict['choch'], ict['retest'], ict['invalid']
        st.markdown("- **일봉 진행 상황**")
        st.markdown(f"    - {mk(s)} ① 스윕 후 회복: " + (f"{_tdate(s['time'])} 직전 저점 {W(s['level'])} 아래 {W(s['low'])}까지 쓸고 회복 ({s['ctx']})" if s
                    else ("스윕 실패(무효화) " + _tdate(inv['time']) if inv else "아직 없음")))
        st.markdown(f"    - {mk(ch and ch['bars_above'] >= CHOCH_SETTLE)} ② CHoCH: " + (f"{_tdate(ch['time'])} 돌파선 {W(ch['level'])} 상향 돌파 · {ch['bars_above']}봉 안착 ({ch['src']})" if ch else "아직 없음"))
        st.markdown(f"    - {mk(rt)} ③ 리테스트: " + (f"{_tdate(rt['time'])} 돌파선 {W(rt['level'])}까지 되돌림 후 지지" if rt else "아직 없음"))
        f = ict['filters']
        n_ok = sum(bool(x) for x in f.values())
        st.markdown(f"- **보조 필터 ({n_ok}/{len(f)})**: " + " · ".join(f"{'✓' if ok else '✗'} {k}" for k, ok in f.items()))
        st.caption("보조 필터는 점수로 더하지 않는 참고용입니다 (스윕 당일·주봉 하락이면 2개 이하일 때 하루 더 확인). "
                   "수요 구간은 강한 주봉 상승 직전의 마지막 음봉(오더블록)과 주봉 가격 공백(FVG)으로 계산합니다.")


def render_ladder(v, lad, curr, rate, qty_dec, equity):
    if lad is not None and lad.get('v11'):
        return render_plan_v11(v, lad, curr, rate, qty_dec, equity)
    _ttl = ("🪜 3단 분할 매수 사다리 (주 단위 · 발목→무릎 · 공통 손절)" if SIZE_MODE == "shares"
            else "🪜 3단 분할 매수 사다리 (손실 한도 30% 스윕 후 회복 · 30% CHoCH · 40% 리테스트 · 공통 손절)")
    with st.expander(_ttl, expanded=v['kind'] == "BUY"):
        if lad is None:
            st.caption("사다리를 만들 데이터가 부족합니다.")
            return
        if lad.get('err'):
            (st.info if "맥락" in lad['err'] else st.error)(lad['err'])
            return
        small = curr * rate < 1000
        names = {1: "1차 · 스윕 후 회복", 2: "2차 · CHoCH 확정", 3: "3차 · 돌파선 리테스트"}
        rows = [{"차수": f"{names[r['n']]}" + (f" ({SHARES_PER_TRANCHE[r['n'] - 1]}주)" if lad.get('shares') else f" (손실 한도 {int(r['weight'] * 100)}%)"),
                 "상태": r['status'], "가격": _won(r['price'], small),
                 "수량": _qty_txt(r['qty'], qty_dec), "금액": _won(r['amount']),
                 "여기까지 산 뒤 손절 시 손실": (f"{_won(r['cum_loss'])} ({r['cum_loss_pct']:.2f}%)" if r['live'] else "-")} for r in lad['rows']]
        rows.append({"차수": "🛑 공통 손절 (무효화)", "상태": "1차 체결 즉시 스탑 주문 · 모든 차수 공통", "가격": _won(lad['sl'], small),
                     "수량": "전량", "금액": "-", "여기까지 산 뒤 손절 시 손실": "-"})
        if rate and abs(float(rate) - 1.0) > 1e-9:      # 미국 주식 등: 증권사 주문 화면에 넣을 달러 가격
            usd = [r['price'] / rate for r in lad['rows']] + [lad['sl'] / rate]
            for row_, u_ in zip(rows, usd):
                row_["달러 (주문용)"] = f"${u_:,.2f}" if u_ >= 1 else f"${u_:,.4f}"
        st.dataframe(pd.DataFrame(rows), hide_index=True)
        oh_ = order_hint(lad, rate, small)
        if oh_ and v['kind'] == "BUY":
            st.info(oh_)
        if rate and abs(float(rate) - 1.0) > 1e-9:
            st.caption("💵 손절 주문은 **달러 가격**으로 거세요. 원화 감시가는 환율이 움직이면 실제 손절 지점이 달라집니다.")
        if lad.get('shares'):
            pl, plp = lad['plan_loss'], lad['plan_loss_pct']
            st.markdown(f"- 계획 총액(남은 차수 모두 체결 시): **{_won(lad['total'])}** · 그 뒤 손절되면 **{_won(pl)} 손실**"
                        + (f" (총자산의 {plp:.1f}%)" if np.isfinite(plp) else "") + f" · 손절 기준: {lad['stop_src']}")
            st.markdown("- **배분 방식(주 단위)**: 가격·손절은 규칙대로, 수량만 차수마다 정한 주식 수입니다 (사이드바에서 변경). "
                        "계좌 크기와 상관없이 같은 수량을 사므로, **손절 시 손실은 종목 가격과 손절폭에 따라 달라집니다.**")
            if lad['notes']:
                st.caption("참고: 원래 규칙이면 크기를 줄이는 구간입니다 — " + ", ".join(lad['notes']) + ". 주 단위에서는 수량을 그대로 두니 더 조심하세요.")
            if np.isfinite(plp) and plp > 20:
                st.error(f"⚠️ 이 계획대로 다 사고 손절되면 총자산의 {plp:.0f}%를 잃습니다. 차수를 줄이거나(예: 1차만) 이번엔 넘어가는 것도 방법입니다.")
            elif np.isfinite(plp) and plp > 10:
                st.warning(f"이 계획대로 다 사고 손절되면 총자산의 {plp:.0f}%를 잃습니다 (큰 편). 손절 주문을 꼭 걸어 두세요.")
        else:
            st.markdown(f"- 계획 총액(남은 차수 모두 체결 시, 실제 수량 기준): **{_won(lad['total'])}** (총자산의 {lad['total'] / equity * 100:.1f}%) · "
                        f"적용 리스크 {lad['risk_eff']:.2f}%" + (f" ({', '.join(lad['notes'])})" if lad['notes'] else "")
                        + f" · 손절 기준: {lad['stop_src']}")
            st.markdown("- **배분 방식**: 손실 한도(총자산 × 리스크)를 30/30/40으로 나눠, 각 차수가 손절 시 자기 몫만 잃도록 수량을 정합니다. "
                        "손절가에 가까운 1차(무릎)일수록 같은 손실로 더 많이 살 수 있어 금액이 커집니다.")
        st.markdown("- **규칙**: ① '지남' 차수는 건너뜁니다 (남은 차수로 몰아 사지 않음) ② 손절가 아래에서는 절대 추가 매수 금지 "
                    "③ 손절가에 닿으면 몇 차까지 샀든 전량 정리 ④ 손절 후 다시 신호가 나오면 새 신호로 봅니다 (복구하려고 수량을 키우지 않기)")
        if lad['capped']:
            st.warning(f"계산된 금액이 한 종목 최대 비중({MAX_POSITION_PCT:g}%)을 넘어 {MAX_POSITION_PCT:g}%로 제한했습니다.")
        if lad.get('single'):
            st.info(f"💡 소액 계좌 단일 진입: 나눠 사면 모든 차수가 0주라, 손실 한도 전체를 {lad['single']}차 한 번에 씁니다 (다른 차수는 생략). "
                    "손절가는 같고, 손절 시 손실은 1회 허용 손실 이내입니다.")
        elif lad.get('over1'):
            o_ = lad['over1']
            st.warning(f"✋ 1주만 사도 손절 시 {_won(o_['loss'])} (총자산의 {o_['pct']:.1f}%)를 잃습니다 — 1회 한도 {_won(o_['limit'])} "
                       f"({lad['risk_eff']:.2f}%)를 넘으므로 **이 종목은 건너뜁니다.** 미국 주식이면 사이드바의 '소수점 매수'를 켜면 규칙대로 살 수 있습니다. "
                       "한도를 넘겨 1주씩 사면 손절 몇 번에 계좌가 크게 줄어듭니다.")
        elif any(r['qty'] == 0 for r in lad['rows'] if r['live']):
            st.info("일부 차수는 수량이 0입니다 (배정 금액이 1주 가격보다 작음). 0인 차수는 건너뛰고 나머지 차수만 삽니다.")
        if v['kind'] != "BUY":
            st.info("지금은 🟢 매수 실행 상태가 아니므로 이 표는 **조건이 충족됐을 때의 예약 계획**입니다. 지금 주문하지 마세요.")
        st.caption(f"※ 손실에는 편도 {SPLIT_COST * 100:.2f}%의 수수료·슬리피지를 포함했습니다. 수량 방식·총자산은 사이드바에서 바꿀 수 있습니다.")



def render_plan_v11(v, lad, curr, rate, qty_dec, equity):
    """v1.1 매수 계획: 1차에 한 번에 · 수량 = 총자산 × 1회 손실 % ÷ 1주 손실 · 추가 매수 없음"""
    with st.expander("🛒 매수 계획 (v1.1 · 1차에 한 번에 · 추가 매수 없음)", expanded=v['kind'] == "BUY"):
        if lad.get('err'):
            (st.info if "맥락" in lad['err'] else st.error)(lad['err'])
            return
        small = curr * rate < 1000
        r = lad['rows'][0]
        us = bool(rate) and abs(float(rate) - 1.0) > 1e-9
        usd = (lambda x: (f"${x / rate:,.2f}" if x / rate >= 1 else f"${x / rate:,.4f}")) if us else (lambda x: "-")
        rows = [{"항목": "1차 매수 (스윕 후 회복)", "상태": r['status'], "가격": _won(r['price'], small), "달러 (주문용)": usd(r['price']),
                 "수량": _qty_txt(r['qty'], qty_dec), "금액": _won(r['amount'])},
                {"항목": "🛑 손절 (체결 즉시 장중 스탑)", "상태": "-", "가격": _won(lad['sl'], small), "달러 (주문용)": usd(lad['sl']),
                 "수량": "전량", "금액": "-"}]
        if not us:
            for x in rows:
                x.pop("달러 (주문용)")
        st.dataframe(pd.DataFrame(rows), hide_index=True)
        oh_ = order_hint(lad, rate, small)
        if oh_ and v['kind'] == "BUY":
            st.info(oh_)
        per = r.get('per_loss', 0.0)
        R1 = equity * RISK_PER_TRADE / 100
        st.markdown(f"- **수량 계산**: 1회 손실 한도 {_won(R1)} (총자산 {_won(equity)} × {RISK_PER_TRADE:g}%) ÷ 1주 손실 {_won(per, small)} "
                    f"= **{_qty_txt(r['qty'], qty_dec)}** · 손절 시 손실 {_won(r['cum_loss'])} ({r['cum_loss_pct']:.2f}%) · 손절 기준: {lad['stop_src']}")
        if lad.get('over1'):
            o_ = lad['over1']
            st.warning(f"✋ 1주만 사도 손절 시 {_won(o_['loss'])} (총자산의 {o_['pct']:.1f}%)를 잃어 한도 {_won(o_['limit'])}를 넘습니다 → **이 종목은 건너뜁니다.**")
        if lad.get('capped'):
            st.caption("계산된 수량이 총자산보다 커서 총자산 이내로 줄였습니다. 실제로는 남은 현금 안에서만 사세요.")
        st.markdown("- **규칙**: ① 1차에 정한 수량을 한 번에 사고 2·3차 추가 매수는 하지 않음 ② 체결 즉시 손절가에 스탑 "
                    "③ 종가가 본전 기준선 위로 마감하면 손절을 평단으로 → 그 뒤 '22봉 최고가 − 3 ATR'을 종가로 깨면 다음 날 시가 전량 매도 "
                    "④ 최대 3종목 · 섹터당 1종목 · 남은 현금 안에서만")
        if v['kind'] != "BUY":
            st.info("지금은 🟢 매수 상태가 아니므로 이 표는 **1차 조건이 충족됐을 때의 예약 계획**입니다. 지금 주문하지 마세요.")
        st.caption(f"※ 1주 손실에는 편도 {SPLIT_COST * 100:.2f}%의 수수료·슬리피지를 포함했습니다. 총자산·1회 손실 %는 사이드바에서 바꿀 수 있습니다.")


# ==========================================
# 📊 기술적 지표 요약 (참고용 · v1.1 매수 판단에는 쓰지 않음)
# ==========================================
TECH_MA_N = (5, 10, 20, 50, 100, 200)


def _tech_sig(v, buy, sell, ob=None, os_=None, hi_ob=True):
    """수치 → 매수/매도/중립/과매수/과매도"""
    if v is None or not np.isfinite(v):
        return "-"
    if ob is not None and v >= ob:
        return "과매수"
    if os_ is not None and v <= os_:
        return "과매도"
    if v > buy:
        return "매수"
    if v < sell:
        return "매도"
    return "중립"


def tech_indicators(d):
    """일봉 또는 주봉(마감 봉) → 오실레이터 12개 · 이동평균 · 피봇 포인트 · 캔들 패턴. 계산 규칙은 흔히 쓰는 기본값"""
    d = d.reset_index(drop=True)
    o, h, l, c = (d[k].astype(float) for k in ('open', 'high', 'low', 'close'))
    last = lambda x: float(x.iloc[-1]) if len(x) and np.isfinite(x.iloc[-1]) else float('nan')
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    osc = []
    # RSI(14) (와일더 평활)
    dlt = c.diff()
    up = dlt.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    dn = (-dlt.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    osc.append(("RSI(14)", last(rsi), _tech_sig(last(rsi), 50, 50, 70, 30)))
    # STOCH(9,6): %K 9일 → 6일 평균
    k9 = 100 * (c - l.rolling(9).min()) / (h.rolling(9).max() - l.rolling(9).min()).replace(0, np.nan)
    stv = last(k9.rolling(6).mean())
    osc.append(("STOCH(9,6)", stv, _tech_sig(stv, 50, 50, 80, 20)))
    # STOCHRSI(14)
    srsi = 100 * (rsi - rsi.rolling(14).min()) / (rsi.rolling(14).max() - rsi.rolling(14).min()).replace(0, np.nan)
    osc.append(("STOCHRSI(14)", last(srsi), _tech_sig(last(srsi), 50, 50, 80, 20)))
    # MACD(12,26)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    osc.append(("MACD(12,26)", last(macd), _tech_sig(last(macd), 0, 0)))
    # ADX(14) + 방향(+DI/−DI)
    upm, dnm = h.diff(), -l.diff()
    pdm = pd.Series(np.where((upm > dnm) & (upm > 0), upm, 0.0))
    ndm = pd.Series(np.where((dnm > upm) & (dnm > 0), dnm, 0.0))
    atr_w = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / atr_w
    ndi = 100 * ndm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / atr_w
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    adx = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    a_, p_, n_ = last(adx), last(pdi), last(ndi)
    osc.append(("ADX(14)", a_, "-" if not np.isfinite(a_) else ("중립" if a_ < 25 else ("매수" if p_ > n_ else "매도"))))
    # Williams %R(14)
    wr = -100 * (h.rolling(14).max() - c) / (h.rolling(14).max() - l.rolling(14).min()).replace(0, np.nan)
    osc.append(("Williams %R(14)", last(wr), _tech_sig(last(wr), -50, -50, -20, -80)))
    # CCI(14)
    tp = (h + l + c) / 3
    md = tp.rolling(14).apply(lambda x: np.mean(np.abs(x - x.mean())), raw=True)
    cci = (tp - tp.rolling(14).mean()) / (0.015 * md.replace(0, np.nan))
    osc.append(("CCI(14)", last(cci), _tech_sig(last(cci), 100, -100, 200, -200)))
    # ATR(14): 최근 50봉 평균과 비교
    atr = tr.rolling(14).mean()
    av = last(atr)
    a50 = last(atr.rolling(50).mean())
    osc.append(("ATR(14)", av, "-" if not np.isfinite(av) else ("변동성 높음" if np.isfinite(a50) and av > a50 else "변동성 낮음")))
    # 14일 범위 위치: 종가 − (14일 최고가 + 최저가)/2
    hl = c - (h.rolling(14).max() + l.rolling(14).min()) / 2
    osc.append(("14일 범위 위치", last(hl), _tech_sig(last(hl), 0, 0)))
    # Ultimate Oscillator(7,14,28)
    bp = c - pd.concat([l, pc], axis=1).min(axis=1)
    trr = pd.concat([h, pc], axis=1).max(axis=1) - pd.concat([l, pc], axis=1).min(axis=1)
    avg = lambda n: bp.rolling(n).sum() / trr.rolling(n).sum().replace(0, np.nan)
    uo = 100 * (4 * avg(7) + 2 * avg(14) + avg(28)) / 7
    osc.append(("Ultimate Oscillator", last(uo), _tech_sig(last(uo), 50, 50, 70, 30)))
    # ROC(12)
    roc = 100 * (c / c.shift(12) - 1)
    osc.append(("ROC(12)", last(roc), _tech_sig(last(roc), 0, 0)))
    # Bull/Bear Power(13): (고가 − EMA13) + (저가 − EMA13)
    e13 = c.ewm(span=13, adjust=False).mean()
    bbp = (h - e13) + (l - e13)
    osc.append(("Bull/Bear Power(13)", last(bbp), _tech_sig(last(bbp), 0, 0)))
    # 이동평균
    px = last(c)
    mas = []
    for n in TECH_MA_N:
        sm = last(c.rolling(n).mean()) if len(c) >= n else float('nan')
        em = last(c.ewm(span=n, adjust=False, min_periods=n).mean()) if len(c) >= n else float('nan')
        f = lambda m: "-" if not np.isfinite(m) else ("매수" if px > m else "매도")
        mas.append((f"MA{n}", sm, f(sm), em, f(em)))
    # 피봇 포인트 (마지막 마감 봉 기준 → 다음 봉에 쓰는 값)
    H, L, C, O = float(h.iloc[-1]), float(l.iloc[-1]), float(c.iloc[-1]), float(o.iloc[-1])
    R = H - L
    P = (H + L + C) / 3
    piv = {"클래식": (L - 2 * (H - P), P - R, 2 * P - H, P, 2 * P - L, P + R, H + 2 * (P - L)),
           "피보나치": (P - R, P - 0.618 * R, P - 0.382 * R, P, P + 0.382 * R, P + 0.618 * R, P + R),
           "카마리야": (C - R * 1.1 / 4, C - R * 1.1 / 6, C - R * 1.1 / 12, P, C + R * 1.1 / 12, C + R * 1.1 / 6, C + R * 1.1 / 4)}
    Pw = (H + L + 2 * C) / 4
    piv["우디"] = (L - 2 * (H - Pw), Pw - R, 2 * Pw - H, Pw, 2 * Pw - L, Pw + R, H + 2 * (Pw - L))
    X = H + 2 * L + C if C < O else (2 * H + L + C if C > O else H + L + 2 * C)
    piv["디마크"] = (np.nan, np.nan, X / 2 - H, X / 4, X / 2 - L, np.nan, np.nan)
    return dict(osc=osc, mas=mas, piv=piv, pats=candle_patterns(d), px=px)


def candle_patterns(d, look=10):
    """최근 look봉 안에서 나온 주요 캔들 패턴 (반전형은 직전 5봉 흐름을 함께 봄) — 신뢰도는 낮은 참고 정보"""
    o, h, l, c = (d[k].to_numpy(dtype=float) for k in ('open', 'high', 'low', 'close'))
    t = pd.to_datetime(d['time']).to_numpy() if 'time' in d.columns else np.arange(len(c))
    n = len(c)
    out = []
    for i in range(max(6, n - look), n):
        body = abs(c[i] - o[i])
        rng = max(h[i] - l[i], 1e-12)
        up_sh = h[i] - max(c[i], o[i])
        lo_sh = min(c[i], o[i]) - l[i]
        down = c[i - 1] < c[i - 6]
        upt = c[i - 1] > c[i - 6]
        pb, po, pc_ = abs(c[i - 1] - o[i - 1]), o[i - 1], c[i - 1]
        bull, bear = c[i] > o[i], c[i] < o[i]
        add = lambda nm, kind, star: out.append((t[i], nm, kind, star))
        if body <= 0.1 * rng:
            add("도지 (Doji)", "중립 · 망설임", 1)
        if lo_sh >= 2 * body and up_sh <= 0.3 * max(body, 1e-12) + 0.1 * rng and body > 0.05 * rng:
            add("망치형 (Hammer)" if down else ("교수형 (Hanging Man)" if upt else "망치 모양"), "상승 반전" if down else ("하락 반전" if upt else "중립"), 1)
        if up_sh >= 2 * body and lo_sh <= 0.3 * max(body, 1e-12) + 0.1 * rng and body > 0.05 * rng:
            add("역망치형 (Inverted Hammer)" if down else ("유성형 (Shooting Star)" if upt else "역망치 모양"),
                "상승 반전" if down else ("하락 반전" if upt else "중립"), 1)
        if bull and pc_ < po and c[i] >= po and o[i] <= pc_ and body > pb:
            add("상승 장악형 (Bullish Engulfing)", "상승 반전", 2 if down else 1)
        if bear and pc_ > po and c[i] <= po and o[i] >= pc_ and body > pb:
            add("하락 장악형 (Bearish Engulfing)", "하락 반전", 2 if upt else 1)
        if pb > 0 and body < 0.5 * pb and max(o[i], c[i]) < max(po, pc_) and min(o[i], c[i]) > min(po, pc_):
            if pc_ < po and down:
                add("상승 잉태형 (Harami Bullish)", "상승 반전", 1)
            elif pc_ > po and upt:
                add("하락 잉태형 (Harami Bearish)", "하락 반전", 1)
        if bull and pc_ < po and o[i] < pc_ and c[i] > (po + pc_) / 2 and c[i] < po:
            add("관통형 (Piercing Line)", "상승 반전", 2)
        if bear and pc_ > po and o[i] > pc_ and c[i] < (po + pc_) / 2 and c[i] > po:
            add("먹구름형 (Dark Cloud Cover)", "하락 반전", 2)
        if i >= 2:
            b2 = abs(c[i - 2] - o[i - 2])
            small1 = pb <= 0.3 * b2 if b2 > 0 else False
            if c[i - 2] < o[i - 2] and small1 and bull and c[i] > (o[i - 2] + c[i - 2]) / 2:
                add("샛별형 (Morning Star)", "상승 반전", 3)
            if c[i - 2] > o[i - 2] and small1 and bear and c[i] < (o[i - 2] + c[i - 2]) / 2:
                add("석별형 (Evening Star)", "하락 반전", 3)
            if all(c[i - k] > o[i - k] for k in range(3)) and c[i] > c[i - 1] > c[i - 2]:
                add("적삼병 (Three White Soldiers)", "상승 지속", 3)
            if all(c[i - k] < o[i - k] for k in range(3)) and c[i] < c[i - 1] < c[i - 2]:
                add("흑삼병 (Three Black Crows)", "하락 지속", 3)
    return out[::-1]


def _tech_summary(sigs):
    b = sum(x == "매수" for x in sigs)
    s_ = sum(x == "매도" for x in sigs)
    nt = sum(x == "중립" for x in sigs)
    tot = b + s_ + nt
    sc = (b - s_) / tot if tot else 0.0
    lab = "적극 매수" if sc >= 0.5 else "매수" if sc >= 0.1 else "적극 매도" if sc <= -0.5 else "매도" if sc <= -0.1 else "중립"
    return lab, b, nt, s_


def render_tech_summary(df, kr=True, key="tech"):
    """🔍 종목 상세: 기술적 지표 요약 (참고용) — 인베스팅닷컴식 오실레이터·이동평균·피봇·캔들 패턴"""
    with st.expander("📊 기술적 지표 요약 (참고 · 매수 판단에는 쓰지 않음)"):
        st.caption("흔히 쓰는 보조 지표를 한눈에 보는 참고 칸이에요. **v1.1 매수 규칙에는 들어가지 않아요.** "
                   "이 지표들은 '지금 추세'를 보기 때문에, 떨어지던 종목이 바닥을 쓸고 올라온 **1차 매수 자리에서는 대부분 '매도'로 나오는 게 정상**이에요.")
        fr = st.radio("기준", ["일봉", "주봉"], horizontal=True, key=f"{key}_tf")
        dc = closed_bars(df)
        d = to_weekly(dc) if fr == "주봉" else dc
        if len(d) < 30:
            st.info("데이터가 부족해요 (30봉 미만).")
            return
        T = tech_indicators(d)
        fmt = (lambda v: "-" if v is None or not np.isfinite(v) else f"{v:,.0f}") if kr else \
              (lambda v: "-" if v is None or not np.isfinite(v) else f"{v:,.2f}")
        num = lambda v: "-" if v is None or not np.isfinite(v) else f"{v:,.2f}"
        o_lab = _tech_summary([x[2] for x in T['osc']])
        m_lab = _tech_summary([x[2] for x in T['mas']] + [x[4] for x in T['mas']])
        a_lab = _tech_summary([x[2] for x in T['osc']] + [x[2] for x in T['mas']] + [x[4] for x in T['mas']])
        c1, c2, c3 = st.columns(3)
        c1.metric("기술적 지표", o_lab[0], f"매수 {o_lab[1]} · 중립 {o_lab[2]} · 매도 {o_lab[3]}", delta_color="off")
        c2.metric("요약", a_lab[0], f"매수 {a_lab[1]} · 중립 {a_lab[2]} · 매도 {a_lab[3]}", delta_color="off")
        c3.metric("이동평균", m_lab[0], f"매수 {m_lab[1]} · 매도 {m_lab[3]}", delta_color="off")
        try:
            bt = pd.Timestamp(d['time'].iloc[-1]).strftime("%Y-%m-%d")
        except Exception:
            bt = "-"
        st.caption(f"기준: {fr} 마감 봉 {bt} · 현재가 {fmt(T['px'])}")
        t1, t2, t3, t4 = st.tabs(["오실레이터", "이동평균", "피봇 포인트", "캔들 패턴"])
        with t1:
            st.dataframe(pd.DataFrame([{"지표": a, "수치": num(v), "신호": g} for a, v, g in T['osc']]), hide_index=True, width="stretch")
            st.caption("매수·매도 개수에는 '과매수·과매도'와 ATR은 넣지 않아요. ADX는 25 이상일 때만 방향(+DI/−DI)을 봐요.")
        with t2:
            st.dataframe(pd.DataFrame([{"이평": nm, "단순": fmt(sm), "단순 신호": sg, "지수": fmt(em), "지수 신호": eg}
                                       for nm, sm, sg, em, eg in T['mas']]), hide_index=True, width="stretch")
            st.caption("현재가가 이평 위면 매수, 아래면 매도로 표시해요." + (" 주봉 MA100·200은 데이터(약 2년)가 부족하면 '-'예요." if fr == "주봉" else ""))
        with t3:
            st.dataframe(pd.DataFrame([{"방식": k, "S3": fmt(v[0]), "S2": fmt(v[1]), "S1": fmt(v[2]), "피봇": fmt(v[3]),
                                        "R1": fmt(v[4]), "R2": fmt(v[5]), "R3": fmt(v[6])} for k, v in T['piv'].items()]),
                         hide_index=True, width="stretch")
            st.caption(f"마지막 마감 봉의 고가·저가·종가로 계산한 다음 {'날' if fr == '일봉' else '주'}의 지지(S)·저항(R) 참고선이에요.")
        with t4:
            if T['pats']:
                st.dataframe(pd.DataFrame([{"날짜": pd.Timestamp(tt).strftime("%Y-%m-%d"), "패턴": nm, "의미": kd, "신뢰도": "★" * st_ + "☆" * (3 - st_)}
                                           for tt, nm, kd, st_ in T['pats']]), hide_index=True, width="stretch")
            else:
                st.caption("최근 10봉 안에 나온 주요 패턴이 없어요.")
            st.caption("반전형 패턴은 직전 5봉 흐름(하락 후 → 상승 반전, 상승 후 → 하락 반전)을 함께 봐요. 캔들 패턴만으로는 신뢰도가 낮아요.")


LT_SPLIT = (0.3, 0.3, 0.4)     # 장기 적립 추가 매수 배분: 지금(또는 첫 구간) / 다음 구간 / 깊은 구간


def long_term_plan(ict, v):
    """
    장기 적립 모드 (손절 없음): 주봉 수요 구간에 나눠 담는 계획 (종목 통화 가격)
      1차 30% : 지금 🟢 신호면 현재가, 아니면 가장 가까운 수요 구간 상단
      2차 30% : 그 아래 구간 중간 (없으면 OTE 중간)
      3차 40% : 더 깊은 구간 중간 (없으면 레인지 하단 + 25%)
      재검토선 : 사용한 가장 깊은 구간 하단 — 주봉 종가가 이 아래면 추가 매수를 멈추고 계획을 다시 봄 (자동 매도 아님)
      추세 확인 : 주봉 CHoCH 기준선 위 주봉 종가 → 체결 안 된 금액을 그때 넣음
    """
    if not ict or not ict.get('ok'):
        return None
    px, rg, wi = ict['px'], ict.get('range') or {}, ict.get('wict') or {}
    zs = sorted([z for z in (ict.get('zones') or []) if z['hi'] < px * 0.995], key=lambda z: z['hi'], reverse=True)
    steps = []
    if v.get('kind') == "BUY":
        steps.append((px, "지금 (앱 🟢 신호)"))
    elif ict.get('near'):
        steps.append((px, "지금 (수요 구간 안)"))
    elif zs:
        z = zs.pop(0)
        steps.append((z['hi'], f"{z['kind']} 상단 (지정가)"))
    def add(pr, why):                               # 앞 차수보다 3% 이상 낮을 때만 (간격이 너무 좁으면 같은 자리)
        if len(steps) < 3 and (not steps or pr < steps[-1][0] * 0.97) and pr < px:
            steps.append((pr, why))
    for z in zs:
        add((z['lo'] + z['hi']) / 2, f"{z['kind']} 중간 (지정가)")
    if rg:
        add((rg['ote_lo'] + rg['ote_hi']) / 2, "주봉 OTE 중간 (지정가)")
        add(rg['lo'] + 0.25 * (rg['hi'] - rg['lo']), "레인지 하단 25% (지정가)")
    steps = steps[:3]
    if not steps:
        return None
    used = [z for z in (ict.get('zones') or []) if any(z['lo'] * 0.995 <= p_ <= z['hi'] * 1.005 for p_, _w in steps)]
    review = min([z['lo'] for z in used], default=steps[-1][0] * 0.92)
    trend = wi.get('level') if wi.get('state') in ("W_DOWN", "W_SWEEP") else None
    return dict(steps=steps, review=review, trend=trend, wstate=wi.get('state', "W_NA"))


def render_long_term(ict, v, rate, qty_dec, premium=None, key="lt"):
    plan = long_term_plan(ict, v)
    with st.expander("🏦 장기 적립 모드 (손절 없음 · 주봉 구간에 나눠 담기)", expanded=False):
        if plan is None:
            st.caption("장기 적립 계획을 만들 데이터가 부족합니다.")
            return
        small = ict['px'] * rate < 1000
        p_adj = (1 + premium['prem']) if (premium and premium.get('prem') is not None) else 1.0
        a1, a2 = st.columns(2)
        with a1:
            budget = st.number_input("추가 매수 예산 (원)", min_value=0.0, value=0.0, step=100_000.0, format="%.0f", key=f"{key}_bud")
        with a2:
            weekly = st.number_input("매주 적립액 (원)", min_value=0.0, value=100_000.0, step=10_000.0, format="%.0f", key=f"{key}_wk")
        budget = budget if isinstance(budget, (int, float)) else 0.0
        weekly = weekly if isinstance(weekly, (int, float)) else 0.0
        rows, q_tot = [], 0.0
        for k, ((pr, why), wt) in enumerate(zip(plan['steps'], LT_SPLIT), start=1):
            krw = pr * rate * p_adj
            amt = budget * wt
            q = _qty_floor(amt / krw, qty_dec) if krw > 0 and amt > 0 else 0.0
            q_tot += q
            rows.append({"차수": f"{k}차 ({int(wt * 100)}%)", "조건": why, "가격": _won(krw, small), "금액": _won(amt) if amt else "-",
                         "예상 수량": _qty_txt(q, qty_dec) if q else "-"})
        st.dataframe(pd.DataFrame(rows), hide_index=True)
        if budget > 0 and q_tot > 0:
            st.caption(f"세 차수 모두 체결되면 평균 매수가 약 {_won(budget / q_tot, small)}")
        st.markdown(f"- **매주 적립**: 가격과 상관없이 매주 {_won(weekly)}씩 삽니다. 떨어질 때 멈추지 않는 것이 핵심입니다.")
        st.markdown(f"- **재검토선**: 주봉 종가가 **{_won(plan['review'] * rate * p_adj, small)}** 아래로 마감하면 추가 매수를 멈추고 계획을 다시 봅니다 (자동 매도 아님 · 적립은 계속).")
        if plan['trend']:
            st.markdown(f"- **추세 확인 매수**: 지정가가 체결되지 않은 채 주봉 종가가 **{_won(plan['trend'] * rate * p_adj, small)}**(주봉 CHoCH) 위로 마감하면 남은 금액을 그때 넣습니다.")
        else:
            st.markdown("- **주봉 추세**: 이미 상승·전환 상태라 지정가가 안 오면 매주 적립만 이어갑니다.")
        st.caption("장기 보유용입니다. 단기 사다리의 손절 규칙은 적용하지 않습니다. 3년 이상 쓰지 않을 돈만, 전체 자산에서 비중 상한을 정해 두고 넣으세요."
                   + (f" 가격은 업비트 기준(김프 {premium['prem'] * 100:+.2f}% 반영)입니다." if p_adj != 1.0 else ""))


def render_dashboard(df, c1, c2, show_hist, rate_text=1.0, rate_chart=1.0, is_commodity=False,
                     captions=(), tf_label=None, htf=None, macro=None, qty_dec=0, premium=None, long_mode=False):
    curr = float(df['close'].iloc[-1])
    fibs = calculate_fibonacci_levels(df, is_commodity=is_commodity)
    bs = bar_status(df) if tf_label == "1일" else None
    dfa = closed_bars(df) if tf_label == "1일" else df          # 일봉 판정은 ICT·참고 지표 모두 마감 봉 기준으로 통일
    # 거시 추세 필터: 일봉은 데이터 안의 200일선(스크리너와 동일), 그 외 프레임은 기존 상위 프레임 방식
    if tf_label == "1일":
        pack, mtf = None, daily_regime(dfa)
    else:
        pack = prepare_htf(htf, tf_label)
        t_last = _naive(df['time']).iloc[-1].to_datetime64().astype('datetime64[ns]')
        mtf = mtf_at(pack, t_last)
    info = analyze_market_cycle(dfa, mtf, macro)
    meta = PHASE_META[info['phase']]
    plan_now = build_trade_plan(info) if info['entry'] in ("TRIGGER", "BREAKOUT") or info['phase'] == "상승" else None
    use_ict = tf_label == "1일"
    if use_ict:                                   # ICT 메인: 주봉 구간 + 일봉 스윕·CHoCH·리테스트 사다리
        ict = ict_analysis(dfa, info)
        v = ict_verdict(info, ict, plan_now if info['entry'] == "TRIGGER" else None, fmt=_disp_fmt(rate_text, curr))
        v = earnings_guard(v, df.attrs.get('ticker'))
        lad = ict_ladder(info, ict, EQUITY, rate_text, qty_dec, grade=v.get('grade') if GRADE_ACTIVE else None)
        # 사다리 가격은 표시 통화(rate_text) 기준 → 원래 통화로 되돌려 차트(rate_chart)에 그림
        extra = [(lad['sl'] / rate_text, "무효화 손절", "#ef5350")] if (lad and not lad.get('err') and rate_text) else []
        if lad and not lad.get('err'):
            extra += [(r['price'] / rate_text, f"{r['n']}차", "#42a5f5") for r in lad['rows'] if r['live']]
        zones = ict.get('zones') if ict else None
        fig_plan = None
    else:                                          # 분봉·주봉·월봉: 기존 결론 + 2분할 플랜
        ict, lad, extra, zones = None, None, [], None
        v = action_verdict(info, plan_now if info['entry'] == "TRIGGER" else None)
        plan2 = entry_plan_2split(info, curr, EQUITY, rate_text, qty_dec)
        fig_plan = plan_now if v['kind'] == "BUY" else None      # 차트의 손절·익절선은 🟢일 때만

    with c1:
        if use_ict:
            render_ict_banner(v, lad, info, ict, curr, rate_text, qty_dec, EQUITY, basis=bs, premium=premium)
            ok_, why_ = trade_scope(df.attrs.get('ticker'), n_bars=len(df) if str(df.attrs.get('tf')) == "1일" else None)
            if not ok_ and not long_mode:
                (st.info if v['kind'] == "BUY" else st.caption)(f"ℹ️ 실전 매매 대상 아님 — {why_}. 실제 돈은 국내·미국 개별주 신호에만 씁니다.")
            render_ladder(v, lad, curr, rate_text, qty_dec, EQUITY)
            if long_mode:
                render_long_term(ict, v, rate_text, qty_dec, premium)
            render_ict_box(ict, info, rate_text)
            if df.attrs.get('ticker') and df.attrs.get('mkt') != "CRYPTO":
                try:
                    render_company(df, rate_text, df.attrs.get('ticker'))
                except Exception:
                    st.caption("기업 정보를 불러오지 못했습니다.")
        else:
            render_action_banner(v, plan2, info, curr, rate_text, qty_dec, EQUITY)
            render_entry_plan(v, plan2, info, curr, rate_text, qty_dec, EQUITY)
            st.caption("ℹ️ ICT 사다리(스윕 → CHoCH → 리테스트)는 '1일' 프레임에서 계산됩니다.")
        for cap in captions:
            st.caption(cap)
        st.divider()
        st.markdown(f"###### 📎 참고 지표 — 국면 {meta['icon']} {info['phase']} ({info['score']}/100점)")
        tot = info['totals']
        st.caption("국면 일치도 — " + " | ".join(f"{k} {tot[k]}" for k in ["매집", "상승", "분배", "하락"])
                   + " · 점수는 '현재 위치 설명'이며 매수 신호가 아닙니다.")
        if info['adjust']:
            st.caption("보정: " + " · ".join(info['adjust']))
        if info['bars'] < 80:
            st.caption("⚠️ 데이터가 짧아 국면 판별 신뢰도가 낮습니다.")
        render_fact_box(info['facts'])
        render_phase_legend()
        render_trade_guide(info, fibs, curr, rate_text)

    with c2:
        history = None
        if show_hist:
            try:
                with st.spinner(f"과거 국면 연산 중... (최근 {HIST_BARS}봉)"):
                    history = cached_phase_history(df, pack, daily=(tf_label == "1일"))
            except Exception as e:
                st.error(f"과거 국면 계산 실패 ({type(e).__name__}): {e}")
        st.plotly_chart(build_chart(df, fibs, rate_chart, history, info, fig_plan, extra_lines=extra, zones=zones), width="stretch")

def render_dashboard_safe(df, c1, c2, show_hist, rate_chart=1.0, is_commodity=False, **kw):
    """고급 분석에서 어떤 예외가 나도 대시보드가 죽지 않도록, 기본 기술적 지표만으로 안전하게 폴백"""
    try:
        render_dashboard(df, c1, c2, show_hist, rate_chart=rate_chart, is_commodity=is_commodity, **kw)
    except Exception as e:
        with c1:
            st.error(f"🔴 절대 매수 금지 — 분석 엔진 오류({type(e).__name__})로 판정하지 못했습니다. 판정할 수 없을 때는 사지 않습니다.")
            st.caption("아래는 참고용 기본 지표입니다.")
            try:
                px = float(df['close'].iloc[-1])
                e20, e50, rsi = _val(df, 'EMA_20'), _val(df, 'EMA_50'), _val(df, 'RSI')
                tr = "정배열" if (e20 and e50 and px > e20 > e50) else "역배열" if (e20 and e50 and px < e20 < e50) else "혼조"
                st.markdown(f"- 현재가 대비 이평선 상태: **{tr}**")
                if rsi is not None:
                    st.markdown(f"- RSI(14): **{rsi:.1f}**")
            except Exception:
                st.markdown("- 기본 지표도 계산하지 못했습니다.")
        with c2:
            try:
                fibs = calculate_fibonacci_levels(df, is_commodity=is_commodity)
                st.plotly_chart(build_chart(df, fibs, rate_chart), width="stretch")
            except Exception:
                st.error("차트를 그리지 못했습니다.")

# ==========================================
# 봉 마감 판정: 장이 열려 있을 때만 마지막 봉을 '진행 중'으로 보고 판정에서 뺌
#   국내(KRX) 09:00~15:30 KST · 미국 09:30~16:00 뉴욕 시간 · 코인 매일 UTC 0시(한국 오전 9시) 마감
# ==========================================
MKT_SESSION = {"KRX": ("Asia/Seoul", (9, 0), (15, 30)), "US": ("America/New_York", (9, 30), (16, 0)),
               "CRYPTO": ("UTC", (0, 0), (24, 0))}
SESSION_BUFFER_MIN = 20     # 장 마감 후 데이터가 확정될 때까지 기다리는 시간 (분)


def market_of(ticker):
    t = str(ticker).upper()
    if "/" in t:
        return "CRYPTO"
    if t.endswith(".KS") or t.endswith(".KQ"):
        return "KRX"
    return "US"


def tag_df(df, mkt, tf_label, ticker=None):
    """로더가 만든 데이터에 시장·프레임·티커 정보를 붙임 (봉 마감 판정 · 실적 일정 조회용). 캐시를 거쳐도 유지됨"""
    if df is not None and not df.empty:
        df.attrs['mkt'], df.attrs['tf'] = mkt, tf_label
        if ticker:
            df.attrs['ticker'] = ticker
    return df


def _bar_date(t, zone):
    ts = pd.Timestamp(t)
    if ts.tzinfo is not None:
        ts = ts.tz_convert(zone)
    return ts.date()


def bar_status(df):
    """
    마지막 봉 상태: dict(live, last, label, stale)
      live  : 장이 열려 있어 아직 진행 중인 봉인가 (이 경우만 판정에서 제외)
      stale : 장이 끝났는데 오늘 봉이 데이터에 없음 (데이터 지연 · 휴장일이면 정상)
    시장 정보가 없는 데이터(백테스트 등)는 모든 봉을 마감 봉으로 봅니다.
    """
    out = dict(live=False, last=None, label="", stale=False, mkt=None)
    if df is None or df.empty or 'time' not in df.columns:
        return out
    mkt, tf = df.attrs.get('mkt'), df.attrs.get('tf', "1일")
    out['mkt'] = mkt
    last = pd.Timestamp(df['time'].iloc[-1])
    out['last'] = last
    if mkt not in MKT_SESSION:
        out['label'] = f"{last:%m/%d} 봉 기준"
        return out
    zone, (oh, om), (ch, cm) = MKT_SESSION[mkt]
    now = pd.Timestamp.now(tz=zone)
    d_last, today = _bar_date(last, zone), now.date()
    if tf != "1일":
        out['live'] = True                      # 분봉·주봉·월봉의 마지막 봉은 항상 진행 중으로 간주
        out['label'] = "마지막 봉 진행 중"
        return out
    if mkt == "CRYPTO":
        out['live'] = d_last >= today
        out['label'] = f"{d_last:%m/%d} 일봉 진행 중 (오전 9시 마감)" if out['live'] else f"{d_last:%m/%d} 마감 봉 (확정)"
        if out['live'] and len(df) > 1:
            prev = _bar_date(df['time'].iloc[-2], zone)
            out['label'] = f"{prev:%m/%d} 마감 봉 기준 (확정) · 오늘 봉은 오전 9시에 마감"
        return out
    close_t = now.normalize() + pd.Timedelta(hours=ch, minutes=cm + SESSION_BUFFER_MIN)
    open_t = now.normalize() + pd.Timedelta(hours=oh, minutes=om)
    weekday = now.weekday() < 5
    out['live'] = bool(d_last == today and now < close_t)
    if out['live']:
        prev = _bar_date(df['time'].iloc[-2], zone) if len(df) > 1 else d_last
        out['label'] = f"{prev:%m/%d} 종가 기준 (확정) · 오늘 봉은 아직 마감 전이라 판정에서 제외"
    else:
        out['label'] = f"{d_last:%m/%d} 종가 기준 (확정)"
        out['stale'] = bool(weekday and now >= close_t and d_last < today) or bool(weekday and open_t <= now and d_last < today and (today - d_last).days > 3)
    return out


def closed_bars(df):
    """판정에 쓸 '마감된 봉'만 남긴 데이터 (진행 중인 마지막 봉만 제외, 이미 제외됐으면 그대로)"""
    if df is None or len(df) < 2:
        return df
    out = df.iloc[:-1] if bar_status(df)['live'] else df.copy(deep=False)
    out.attrs['closed'] = True          # 이미 마감 봉만 남았다는 표시 → 국면 엔진이 마지막 봉을 또 빼지 않음
    return out


# ==========================================
# 데이터 로더 (모든 외부 호출 예외 처리 · 타임아웃 · 다중 소스 폴백)
# ==========================================
CRYPTO_EXCHANGES = ["okx", "kraken", "coinbase", "upbit", "bybit", "binance"]   # 2026-12-20: 바이낸스·바이비트는 미국 서버 접속 차단(451/403)이 잦아 뒤로
EXCHANGE_LIMIT = {"upbit": 200}  # 거래소별 1회 조회 상한

CRYPTO_DAILY_BARS = 730     # 코인 일봉은 약 2년치를 여러 번 나눠 받아 주봉 수요 구간을 충분히 계산


def _fetch_crypto_history(ex, symbol, tf, lim):
    """일봉 약 2년치를 since 기준으로 나눠 조회. 실패하면 한 번만 조회한 결과로 대체"""
    try:
        day = 86_400_000
        since = ex.milliseconds() - CRYPTO_DAILY_BARS * day
        out = []
        for _ in range(int(CRYPTO_DAILY_BARS / max(lim, 1)) + 2):
            part = ex.fetch_ohlcv(symbol, timeframe=tf, since=since, limit=lim)
            if not part:
                break
            out += part
            nxt = part[-1][0] + day
            if nxt <= since or len(part) < 2:
                break
            since = nxt
            if since > ex.milliseconds():
                break
        if len(out) >= 120:
            return out
    except Exception:
        pass
    return ex.fetch_ohlcv(symbol, timeframe=tf, limit=lim)


@st.cache_data(ttl=60)
def load_crypto(symbol, tf_label):
    """여러 거래소를 순서대로 시도. (df, 사용한 거래소, 에러요약) 반환. 전부 실패해도 예외를 내지 않음."""
    tf_map = {"15분": "15m", "1시간": "1h", "4시간": "4h", "1일": "1d", "주봉": "1w", "월봉": "1M"}
    tf = tf_map.get(tf_label)
    errors = []
    if tf is None:
        return pd.DataFrame(), None, f"지원하지 않는 프레임: {tf_label}"
    for name in CRYPTO_EXCHANGES:
        try:
            ex = getattr(ccxt, name)({"timeout": 8000, "enableRateLimit": True})
            lim = min(300, EXCHANGE_LIMIT.get(name, 300))
            bars = _fetch_crypto_history(ex, symbol, tf, lim) if tf == "1d" else ex.fetch_ohlcv(symbol, timeframe=tf, limit=lim)
            if not bars:
                errors.append(f"{name}: 빈 데이터")
                continue
            df = pd.DataFrame(bars, columns=['time', 'open', 'high', 'low', 'close', 'volume'])
            df['time'] = pd.to_datetime(df['time'], unit='ms')
            df = df.drop_duplicates('time').sort_values('time').dropna(subset=['close']).reset_index(drop=True)
            df['volume'] = df['volume'].fillna(0)
            df = add_indicators(df)
            return tag_df(df, "CRYPTO", tf_label, symbol), name, None
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}")
    return pd.DataFrame(), None, " / ".join(errors)

@st.cache_data(ttl=120, show_spinner=False)
def upbit_premium(symbol):
    """업비트 원화 가격이 해외 USDT 시세 × 환율보다 얼마나 비싼지(김프). 실패하면 None"""
    try:
        base = str(symbol).split("/")[0].upper()
        up = ccxt.upbit({"timeout": 5000}).fetch_ticker(f"{base}/KRW")['last']
        glob = None
        for name in ("binance", "okx", "bybit"):
            try:
                glob = getattr(ccxt, name)({"timeout": 5000}).fetch_ticker(f"{base}/USDT")['last']
                if glob:
                    break
            except Exception:
                continue
        if not up or not glob or not KRW_RATE:
            return None
        return dict(prem=float(up) / (float(glob) * KRW_RATE) - 1, upbit=float(up), usdt=float(glob))
    except Exception:
        return None


EARN_GUARD_DAYS = 5          # 실적 발표가 이 일수 안에 있으면 🟢 매수 대신 '실적 후 판단'
HIGH_VOL_ATR_PCT = 5.0       # 하루 평균 변동폭(ATR)이 가격의 이 %를 넘으면 '출렁임이 큰 종목'
HIGH_VOL_BETA = 2.0          # 또는 베타가 이 값 이상


def _num(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except Exception:
        return None


@st.cache_data(ttl=43200, show_spinner=False)
def company_info(ticker):
    """
    기업 정보 (12시간 저장): 다음 실적일 · 최근 실적(예상 대비) · 주요 통계 · 애널리스트 의견.
    yfinance 기준이라 미국 주식이 가장 잘 채워지고, 국내 주식은 일부만, 코인은 없음. 실패한 항목은 비워 둠
    """
    out = dict(ok=False, next_earn=None, earn_hist=[], stats={}, analyst={}, src="yfinance")
    if not ticker or "/" in str(ticker):
        return out
    try:
        tk = yf.Ticker(ticker)
    except Exception:
        return out
    # 다음 실적일
    try:
        cal = tk.calendar
        ed = None
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date") or cal.get("earningsDate")
        elif hasattr(cal, "loc"):
            ed = list(cal.loc["Earnings Date"]) if "Earnings Date" in cal.index else None
        if isinstance(ed, (list, tuple)):
            ed = ed[0] if ed else None
        if ed is not None:
            out['next_earn'] = pd.Timestamp(ed).tz_localize(None).normalize() if pd.Timestamp(ed).tzinfo else pd.Timestamp(ed).normalize()
    except Exception:
        pass
    # 최근 실적 (예상 대비)
    try:
        eh = tk.get_earnings_dates(limit=12)
        if eh is not None and not eh.empty:
            eh = eh.copy()
            idx = pd.to_datetime(eh.index)
            eh.index = idx.tz_localize(None) if idx.tz is not None else idx
            now = pd.Timestamp.now().normalize()
            fut = eh[eh.index >= now].sort_index()
            if out['next_earn'] is None and not fut.empty:
                out['next_earn'] = fut.index[0].normalize()
            past = eh[eh.index < now].sort_index(ascending=False).head(4)
            for t, r in past.iterrows():
                out['earn_hist'].append(dict(date=t, est=_num(r.get("EPS Estimate")), act=_num(r.get("Reported EPS")),
                                             surp=_num(r.get("Surprise(%)"))))
    except Exception:
        pass
    # 주요 통계 · 애널리스트
    try:
        info = tk.info or {}
        g = lambda k: _num(info.get(k))
        out['stats'] = dict(mcap=g("marketCap"), beta=g("beta"), pe=g("trailingPE"), fpe=g("forwardPE"),
                            rev_g=g("revenueGrowth"), margin=g("profitMargins"), hi52=g("fiftyTwoWeekHigh"),
                            lo52=g("fiftyTwoWeekLow"), cur=info.get("currency"), sector=info.get("sector"))
        out['analyst'] = dict(mean=g("targetMeanPrice"), lo=g("targetLowPrice"), hi=g("targetHighPrice"),
                              n=g("numberOfAnalystOpinions"), rec=info.get("recommendationKey"))
    except Exception:
        pass
    out['ok'] = bool(out['next_earn'] is not None or out['earn_hist'] or any(v is not None for v in out['stats'].values()))
    return out


def earnings_days(ticker):
    """다음 실적 발표까지 남은 일수 (오늘 = 0, 모르면 None)"""
    try:
        ne = company_info(ticker).get('next_earn')
        if ne is None:
            return None, None
        d = (pd.Timestamp(ne).normalize() - pd.Timestamp.now().normalize()).days
        return d, pd.Timestamp(ne)
    except Exception:
        return None, None


EARN_SOON_DAYS = 7           # 장기 탭·중·장기 알림: 이 일수 안이면 '실적 발표 임박' 표시 (표시만 · 판정에는 안 씀)


def next_earnings_date(calendar, ticker):
    """야후 calendar → (다음 실적 발표일, 오늘). 거래소 현지 날짜 기준. 날짜가 없거나 이미 지났으면 None"""
    kr = str(ticker).upper().endswith((".KS", ".KQ"))
    today = pd.Timestamp.now(tz="Asia/Seoul" if kr else "America/New_York").tz_localize(None).normalize()
    try:
        ed = calendar.get("Earnings Date") if isinstance(calendar, dict) else None
        ed = list(ed) if isinstance(ed, (list, tuple)) else [ed]
        days = [pd.Timestamp(x) for x in ed if x is not None]
        days = [(x.tz_localize(None) if x.tzinfo else x).normalize() for x in days if not pd.isna(x)]
        return min((x for x in days if x >= today), default=None), today
    except Exception:
        return None, today


def earnings_label(calendar, ticker):
    """'실적 D-5 (1/28)' · 7일 이내면 '⚠️ 실적 발표 임박' · 날짜를 모르면 '실적일 확인 안 됨' (표시 전용)"""
    dt_, today = next_earnings_date(calendar, ticker)
    if dt_ is None:
        return "실적일 확인 안 됨"
    d = (dt_ - today).days
    return f"실적 {'D-DAY' if d == 0 else f'D-{d}'} ({dt_.month}/{dt_.day})" + (" ⚠️ 실적 발표 임박" if d <= EARN_SOON_DAYS else "")


def earnings_guard(v, ticker, fmt_date=True):
    """🟢 매수 결론인데 실적 발표가 EARN_GUARD_DAYS일 안이면 '⏳ 실적 후 판단'으로 바꿈 (매수 규칙이 아니라 이벤트 안전장치)"""
    if not v or v.get('kind') != "BUY" or not ticker:
        return v
    d, dt_ = earnings_days(ticker)
    if d is None or not (0 <= d <= EARN_GUARD_DAYS):
        return v
    v = dict(v)
    v.update(kind="WAIT", earn_wait=True, earn_d=d,
             reasons=[f"📅 실적 발표가 {'오늘' if d == 0 else f'{d}일 뒤'}({dt_:%m/%d})입니다 — 발표 전에는 사지 않습니다.",
                      "실적 발표 날은 하루에 크게 갭이 생겨 손절 주문이 손절가보다 훨씬 아래에서 체결될 수 있습니다. "
                      "발표 뒤 종가로 신호가 유지되는지 다시 확인하세요."] + v.get('reasons', [])[:1])
    return v


def vol_profile(df, ticker=None):
    """출렁임 정도: ATR % · 베타 · 적자 여부 → (경고 여부, 문장)"""
    try:
        atr = _val(df, 'ATR_ABS')
        px = float(df['close'].iloc[-1])
        atr_pct = atr / px * 100 if atr and px else None
    except Exception:
        atr_pct = None
    st_ = (company_info(ticker).get('stats') or {}) if ticker else {}
    beta, margin = st_.get('beta'), st_.get('margin')
    big = bool((atr_pct and atr_pct >= HIGH_VOL_ATR_PCT) or (beta and beta >= HIGH_VOL_BETA))
    bits = []
    if atr_pct:
        bits.append(f"하루 평균 {atr_pct:.1f}% 움직임")
    if beta:
        bits.append(f"베타 {beta:.1f}")
    if margin is not None and margin < 0:
        bits.append("적자 기업")
    return big, " · ".join(bits), atr_pct


def render_company(df, rate, ticker):
    """🏢 기업 정보 (접는 칸): 주요 통계 · 실적 · 애널리스트 · 기간별 수익률. 매수 판단에는 쓰지 않는 참고 정보"""
    ci = company_info(ticker)
    with st.expander("🏢 기업 정보 (참고 · 매수 판단에는 쓰지 않음)", expanded=False):
        rets = [(lab, _ret_since(df, dd)) for lab, dd in (("1주", 7), ("1개월", 30), ("3개월", 91), ("6개월", 182), ("1년", 365))]
        st.markdown("**기간별 수익률**: " + " · ".join(f"{lab} {_fmt_pct(r)}" for lab, r in rets))
        if not ci.get('ok'):
            st.caption("이 종목은 기업 정보를 가져오지 못했습니다 (국내 종목·ETF·코인은 yfinance 정보가 적습니다).")
            return
        d, dt_ = earnings_days(ticker)
        if d is not None:
            tag = " ⚠️ 이 기간에는 새로 사지 않습니다" if 0 <= d <= EARN_GUARD_DAYS else ""
            st.markdown(f"**📅 다음 실적 발표**: {dt_:%Y-%m-%d} (D-{d}){tag}" if d >= 0 else f"**📅 최근 실적 발표**: {dt_:%Y-%m-%d}")
        sts = ci.get('stats') or {}
        cur = sts.get('cur') or ""
        def money(v):
            if v is None:
                return "-"
            for u, k in ((1e12, "조"), (1e9, "B"), (1e6, "M")):
                if abs(v) >= u:
                    return f"{v / u:,.2f}{k} {cur}"
            return f"{v:,.0f} {cur}"
        rows = [("시가총액", money(sts.get('mcap'))), ("업종", sts.get('sector') or "-"),
                ("베타 (시장 대비 출렁임)", f"{sts['beta']:.2f}" if sts.get('beta') else "-"),
                ("PER (지난 12개월 · 예상)", f"{sts['pe']:.1f} · {sts['fpe']:.1f}" if sts.get('pe') and sts.get('fpe') else
                 (f"- · {sts['fpe']:.1f}" if sts.get('fpe') else "적자 또는 없음")),
                ("매출 성장 (전년 대비)", _fmt_pct(sts.get('rev_g'))), ("순이익률", _fmt_pct(sts.get('margin'))),
                ("52주 범위", f"{sts['lo52']:,.2f} ~ {sts['hi52']:,.2f}" if sts.get('lo52') and sts.get('hi52') else "-")]
        st.dataframe(pd.DataFrame(rows, columns=["항목", "값"]), hide_index=True)
        eh = ci.get('earn_hist') or []
        if eh:
            beat = sum(1 for e in eh if e['act'] is not None and e['est'] is not None and e['act'] >= e['est'])
            st.markdown(f"**최근 실적 (예상 대비)**: 최근 {len(eh)}번 중 **{beat}번** 예상 이상")
            st.dataframe(pd.DataFrame([{"발표일": f"{e['date']:%Y-%m-%d}", "예상 EPS": "-" if e['est'] is None else f"{e['est']:.2f}",
                                        "실제 EPS": "-" if e['act'] is None else f"{e['act']:.2f}",
                                        "차이": "-" if e['surp'] is None else f"{e['surp']:+.1f}%"} for e in eh]), hide_index=True)
        an = ci.get('analyst') or {}
        if an.get('mean') and an.get('n'):
            rec = {"strong_buy": "적극 매수", "buy": "매수", "hold": "보유", "underperform": "비중 축소", "sell": "매도"}.get(an.get('rec'), an.get('rec') or "-")
            st.caption(f"애널리스트 {int(an['n'])}명 · 평균 의견 {rec} · 목표가 평균 {an['mean']:,.2f} (범위 {an.get('lo') or 0:,.2f}~{an.get('hi') or 0:,.2f}) "
                       "— 목표가는 늦게 바뀌고 낙관적으로 나오는 경향이 있어 참고만 하세요.")
        big, txt, _a = vol_profile(df, ticker)
        if txt:
            st.caption(("⚠️ 출렁임이 큰 종목: " if big else "출렁임: ") + txt)
        st.caption(f"출처: {ci.get('src')} (12시간마다 갱신). 실적 날짜는 출처마다 하루 이틀 다를 수 있습니다.")


def load_yf_data(ticker, tf_label):
    """주식/원자재 공통 yfinance 로더. (df, 에러메시지) 반환"""
    tf_map = {"15분": "15m", "1시간": "60m", "4시간": "60m", "1일": "1d", "주봉": "1wk", "월봉": "1mo"}
    yf_tf = tf_map.get(tf_label)
    if yf_tf is None:
        return pd.DataFrame(), f"지원하지 않는 프레임: {tf_label}"
    period = "60d" if yf_tf in ["15m", "60m"] else ("2y" if yf_tf == "1d" else "10y")
    try:
        df = yf.download(ticker, period=period, interval=yf_tf, auto_adjust=True, progress=False, timeout=10)
        out, err = _prep_yf_frame(df, tf_label)
        if tf_label == "1일" and out is not None and not out.empty:
            out = _patch_today_bar(out, ticker)
        return tag_df(out, market_of(ticker), tf_label, ticker), err
    except Exception as e:
        return pd.DataFrame(), f"{type(e).__name__}: {e}"


def _patch_today_bar(df, ticker):
    """
    야후 일봉에 오늘 봉이 아직 없을 때(국내 종목에서 종종 늦음) 1시간봉으로 오늘 봉을 만들어 붙임.
    장중이면 '진행 중' 봉으로 판정에서 빠지고, 장 마감 후면 확정 봉으로 쓰입니다. 실패하면 원래 데이터 그대로.
    """
    try:
        mkt = market_of(ticker)
        zone = MKT_SESSION[mkt][0]
        now = pd.Timestamp.now(tz=zone)
        if now.weekday() >= 5:
            return df
        last = _bar_date(df['time'].iloc[-1], zone)
        if last >= now.date():
            return df
        oh, om = MKT_SESSION[mkt][1]
        if now < now.normalize() + pd.Timedelta(hours=oh, minutes=om):
            return df
        h = yf.download(ticker, period="5d", interval="60m", auto_adjust=True, progress=False, timeout=10)
        if h is None or h.empty:
            return df
        if isinstance(h.columns, pd.MultiIndex):
            h.columns = h.columns.get_level_values(0)
        idx = h.index.tz_convert(zone) if h.index.tz is not None else h.index.tz_localize(zone)
        today = h[idx.date == now.date()].dropna(subset=['Close'])
        if today.empty:
            return df
        t0 = df['time'].iloc[-1]
        new_t = pd.Timestamp(now.date())
        if getattr(t0, 'tzinfo', None) is not None:
            new_t = new_t.tz_localize(t0.tzinfo)
        row = dict(time=new_t, open=float(today['Open'].iloc[0]), high=float(today['High'].max()),
                   low=float(today['Low'].min()), close=float(today['Close'].iloc[-1]), volume=float(today['Volume'].fillna(0).sum()))
        base = df[['time', 'open', 'high', 'low', 'close', 'volume']]
        merged = pd.concat([base, pd.DataFrame([row])], ignore_index=True)
        out = add_indicators(merged)
        out.attrs['patched'] = True
        return out
    except Exception:
        return df

def _prep_yf_frame(df, tf_label):
    """yfinance 응답(단일 종목) → 앱 공통 형식 + 지표. (df, 에러메시지) 반환. 단일 조회와 스크리너 묶음 조회가 함께 사용"""
    try:
        if df is None or df.empty:
            return pd.DataFrame(), "yfinance에서 빈 데이터가 반환되었습니다."
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.reset_index()
        df.columns = [str(c).lower() for c in df.columns]
        df = df.rename(columns={'date': 'time', 'datetime': 'time', 'index': 'time'})
        if 'time' not in df.columns:   # yfinance 반환 형태가 바뀌어도 시간 축을 찾아서 쓰도록 보강
            cand = [c for c in df.columns if pd.api.types.is_datetime64_any_dtype(df[c])]
            if not cand:
                return pd.DataFrame(), "yfinance 응답에서 시간 컬럼을 찾지 못했습니다."
            df = df.rename(columns={cand[0]: 'time'})
        missing = [c for c in ('open', 'high', 'low', 'close', 'volume') if c not in df.columns]
        if missing:
            return pd.DataFrame(), f"yfinance 응답에 필요한 컬럼이 없습니다: {', '.join(missing)}"

        df = df.dropna(subset=['close']).reset_index(drop=True)       # 값이 비어 있는 마지막 봉(nan) 제거
        df['volume'] = df['volume'].fillna(0)
        if df.empty:
            return pd.DataFrame(), "yfinance에서 유효한 가격이 없습니다."
        if tf_label == "4시간":
            df['time'] = pd.to_datetime(df['time'])
            df = df.set_index('time')
            df = df.resample('4h').agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna().reset_index()

        df = add_indicators(df)
        return df, None
    except Exception as e:
        return pd.DataFrame(), f"{type(e).__name__}: {e}"

@st.cache_data(ttl=300)
def load_yf_cached(ticker, tf_label):
    return load_yf_data(ticker, tf_label)

def load_htf_safe(loader, up_tf):
    """상위 프레임 로드. 어떤 이유로든 실패하면 None (MTF 필터만 생략하고 계속 진행)"""
    if not up_tf:
        return None
    try:
        res = loader(up_tf)
        d = res[0]
        return d if (d is not None and len(d) > 0) else None
    except Exception:
        return None


# ==========================================
# 💼 포지션 관리(매도 판단): 매수 판정 지표를 매도 관점으로 역활용 (가격은 종목 통화 기준)
# ==========================================
SELL_TRAIL_N = 22          # 트레일링 기준 고점을 찾는 최근 봉 수 (약 1개월)

def sell_analysis(df, avg_px, qty, qty_dec=0):
    """
    보유 종목 청산 분석.
      ① 1차 구조적 익절가 (50%): 현재가보다 1 ATR 이상 위의 가장 가까운 매물대 저항
      ② 잔여 50% 트레일링 스탑: 최근 22봉 최고가 − 3 ATR (매일 갱신, 올리기만)
      ③ 위험 알림
         🔴 즉시 전량 매도 : 종가가 트레일링 스탑 아래 마감 / 직전 저점(ISSL) 종가 이탈(구조 붕괴)
         🟠 절반 익절      : 고점 징후 2개 이상 (분배 국면, 약세 다이버전스, 고점권 대량 윗꼬리, OBV 약세, VAH 돌파 실패, 바로 위 저항)
         🟡 보유 · 주의    : 고점 징후 1개
         🟢 보유 유지      : 해당 없음
    고점 징후(분배 등)는 예측력이 검증되지 않아 '즉시 매도'가 아니라 '절반 익절' 단계로만 씁니다.
    """
    dc = closed_bars(df)                                # 마감 확정 봉 (장중이면 오늘 봉 제외)
    mtf = daily_regime(dc)
    info = analyze_market_cycle(dc, mtf, None, False)
    F = _features(dc.tail(200))
    L = info['levels']
    atr = L.get('atr_abs') or 0.0
    px = float(df['close'].iloc[-1])                    # 현재가(장중 포함)
    last_close = float(dc['close'].iloc[-1])
    hh = float(dc['high'].tail(SELL_TRAIL_N).max())
    trail = hh - TP3_TRAIL_ATR * atr if atr else None
    tp, tp_lab = structural_target(L, px, atr) if atr else (None, "-")

    hard, soft = [], []
    if trail is not None and last_close < trail:
        hard.append(f"종가가 트레일링 스탑({_fmt_price(trail)}) 아래로 마감했습니다.")
    if info['entry'] in ("WHIPSAW", "DOWN"):
        hard.append("직전 저점(ISSL)을 종가로 이탈해 상승 구조가 무너졌습니다 (Bearish CHoCH).")
    if info['phase'] == "분배":
        soft.append(f"분배 국면 판정 ({info['score']}점): 고점권 거래량·윗꼬리·고점 하락 징후")
    if F.bear_rsi or F.bear_macd:
        soft.append("약세 다이버전스: 가격은 고점을 높였는데 " + " · ".join(
            k for k, ok in (("RSI", F.bear_rsi), ("MACD", F.bear_macd)) if ok) + "는 낮아짐")
    if F.dist_climax:
        soft.append("고점권 대량 거래 + 긴 윗꼬리: 물량을 넘기는 흔적")
    elif F.wick_cluster:
        soft.append(f"고점권에서 최근 10봉 중 윗꼬리 캔들 {F.wick_cnt}개")
    if F.bear_obv:
        soft.append("가격은 버티는데 OBV(거래량 흐름)가 줄어듦")
    if F.va_fail:
        soft.append("매물대 상단(VAH) 돌파 실패 후 되밀림")
    e20 = _val(dc, 'EMA_20')
    if e20 and last_close < e20 and len(dc) > 1 and float(dc['close'].iloc[-2]) >= _val(dc, 'EMA_20', -2, e20):
        soft.append(f"종가가 20일선({_fmt_price(e20)}) 아래로 막 내려옴")
    if len(dc) > 21:
        lb = dc.iloc[-1]
        vmed = float(dc['volume'].iloc[-21:-1].median())
        if lb['close'] < lb['open'] and vmed > 0 and lb['volume'] >= 1.5 * vmed and last_close >= float(dc['close'].tail(60).quantile(0.7)):
            soft.append("고점권에서 거래량이 터진 음봉 (평소의 1.5배 이상)")
    near = [(v, lab) for lab, v in (L.get('resistances') or []) if v is not None and px < v <= px + 0.5 * atr]
    if near:
        v0, lab0 = min(near)
        soft.append(f"바로 위 저항({lab0} {_fmt_price(v0)})에 근접")

    if hard:
        level = "SELL_ALL"
    elif len(soft) >= 2:
        level = "SELL_HALF"
    elif len(soft) == 1:
        level = "CAUTION"
    else:
        level = "HOLD"

    q1 = _qty_floor(qty * 0.5, qty_dec)
    q2 = qty - q1
    return dict(info=info, px=px, last_close=last_close, atr=atr, trail=trail, trail_base=hh, tp=tp, tp_label=tp_lab,
                hard=hard, soft=soft, level=level, q1=q1, q2=q2, mtf=mtf,
                pnl=(px - avg_px) * qty, pnl_pct=(px / avg_px - 1) * 100 if avg_px else None,
                pnl_tp=(tp - avg_px) * q1 if tp is not None else None,
                pnl_trail=(trail - avg_px) * q2 if trail is not None else None,
                pnl_trail_all=(trail - avg_px) * qty if trail is not None else None)


SELL_STYLE = {
    "SELL_ALL":  dict(title="🔴 즉시 전량 매도", bg="#c62828"),
    "SELL_HALF": dict(title="🟠 절반 익절 (비중 축소)", bg="#e65100"),
    "CAUTION":   dict(title="🟡 보유 · 주의", bg="#b28704"),
    "HOLD":      dict(title="🟢 보유 유지", bg="#2e7d32"),
}


POS_STYLE = {
    "STOP":    dict(title="🔴 손절: 전량 매도", bg="#c62828"),
    "EXIT":    dict(title="🔴 전량 매도 (추세 이탈 · 본전 스탑)", bg="#c62828"),
    "HALF":    dict(title="🟠 절반 익절 (비중 축소)", bg="#e65100"),
    "TP1":     dict(title="🟠 1차 익절 (50%)", bg="#e65100"),
    "ADD":     dict(title="🔵 추가 매수", bg="#1565c0"),
    "CAUTION": dict(title="🟡 보유 · 주의", bg="#b28704"),
    "HOLD":    dict(title="🟢 보유 유지", bg="#2e7d32"),
}
POS_TP1_R = 2.0        # 1차 익절 최소 거리 (평단 − 손절가의 2배)
POS_MODES = ["사다리 1차까지 매수", "사다리 2차까지 매수", "사다리 3차까지 매수", "사다리와 무관하게 보유"]


def position_suggest_stop(df, avg_px, qty, bought, qty_dec=0, equity=10_000_000.0, rate=1.0):
    """포지션 관리 탭의 '내 손절가' 기본값 (종목 통화). 사다리면 무효화 손절, 아니면 트레일링"""
    r = sell_analysis(df, avg_px, qty, qty_dec)
    if bought:
        ict = ict_analysis(df, r['info'])
        lad = ict_ladder(r['info'], ict, equity, rate, qty_dec)
        if lad and not lad.get('err') and lad.get('sl'):
            return lad['sl'] / rate, "사다리 무효화 손절 (스윕 저점 − 0.25 ATR)"
        if r['info']['levels'].get('issl') and r['info']['levels']['issl'] < r['px']:
            return r['info']['levels']['issl'] - ICT_STOP_BUF_ATR * r['atr'], "직전 저점 − 0.25 ATR"
    if r['trail']:
        return r['trail'], f"트레일링 (최근 {SELL_TRAIL_N}봉 고점 − {TP3_TRAIL_ATR:g} ATR)"
    return r['px'] - 2 * r['atr'], "현재가 − 2 ATR"


# v1.2 청산 = A 하나 (2026-11-19 확정). 수익 보호형(K)·1:1 따라 올리기·반반·부분 익절·눌림 추매는 검증에서 탈락 또는 보류
#   (backtest/exit_validate.py · v12_validate.py 결과: 일찍 팔수록 신호당 −0.06~−0.35R, 추매 효과는 2025년 한 해에 집중)
EXIT_TRAIL_N, EXIT_TRAIL_ATR = 22, 3.0   # 검증된 청산: 본절 이동 후 '최근 22봉 최고가 − 3 ATR' (backtest/robust_validate.py simulate_exit와 같음)


def validated_exit(df, entry_date, entry, stop, be_line):
    """
    백테스트 청산 규칙(simulate_exit)을 첫 매수일부터 마지막 마감 봉까지 그대로 따라가 '지금 상태'를 돌려줌 (종목 통화)
      ① 본절 전  : 장중 저가가 손절가에 닿으면 손절 (스탑 주문)
      ② 종가 ≥ 본절 기준선(돌파선, 없으면 평단 + 1R) → 손절가를 평단가로 올림 (여전히 장중 스탑)
      ③ 본절 후  : 매일 '최근 22봉 최고가 − 3 ATR'로 손절선을 올리기만 함.
                   손절선이 평단보다 높아지면 장중 스탑이 아니라 '종가가 손절선 아래 마감 → 다음 날 시가 전량 매도'
    """
    dc = closed_bars(df)
    tm = pd.to_datetime(dc['time'])
    try:
        tm = tm.dt.tz_localize(None)
    except (TypeError, AttributeError):
        pass
    o, h, l, c = (dc[k].to_numpy(dtype=float) for k in ('open', 'high', 'low', 'close'))
    n = len(c)
    pc = np.r_[c[0], c[:-1]]
    atr = pd.Series(np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))).rolling(14).mean().to_numpy()
    hh = pd.Series(h).rolling(EXIT_TRAIL_N, min_periods=1).max().to_numpy()
    k0 = int(np.searchsorted(tm.dt.normalize().to_numpy(), np.datetime64(pd.Timestamp(entry_date).normalize())))
    line = float(hh[-1] - EXIT_TRAIL_ATR * atr[-1]) if n and np.isfinite(atr[-1]) else None   # 오늘 기준 추세선 (참고)
    out = dict(state="HOLD", be=False, sl=float(stop), be_time=None, hit_time=None, hit_px=None, k0=k0, n=n, line=line)
    if k0 >= n:
        return out                                            # 아직 마감된 봉이 없음 (오늘 산 경우)
    sl, be = float(stop), False
    for k in range(k0, n):
        if not be:
            if l[k] <= sl:
                return dict(out, state="STOPPED", sl=sl, hit_time=tm.iloc[k], hit_px=(min(o[k], sl) if k > k0 else sl))
            if c[k] >= be_line:
                be, sl = True, max(sl, entry)
                out['be_time'] = tm.iloc[k]
        else:
            if l[k] <= entry and sl <= entry:
                return dict(out, state="STOPPED_BE", be=True, sl=sl, hit_time=tm.iloc[k], hit_px=min(o[k], entry))
            if c[k] < sl:
                return dict(out, state="EXIT", be=True, sl=sl, hit_time=tm.iloc[k], hit_px=None, late=k < n - 1)
        if be and np.isfinite(atr[k]):
            sl = max(sl, float(hh[k]) - EXIT_TRAIL_ATR * float(atr[k]))
    return dict(out, be=be, sl=sl)


def signal_choch_level(df, entry_date, window=500):
    """첫 매수일 전날(신호 봉) 기준의 돌파선(CHoCH) — 백테스트가 본절 기준으로 쓰는 값과 같게 '매수 당시' 구조로 계산.
    오늘 구조로 다시 계산하면 날마다 값이 바뀌어 손절선이 백테스트와 달라질 수 있음"""
    try:
        t = pd.to_datetime(df['time'])
        try:
            t = t.dt.tz_localize(None)
        except (TypeError, AttributeError):
            pass
        raw = df.loc[(t < pd.Timestamp(entry_date).normalize()).to_numpy(), ['time', 'open', 'high', 'low', 'close', 'volume']]
        if len(raw) < 120:
            return None
        w = raw.tail(window).reset_index(drop=True)
        d = add_indicators(w)
        info = analyze_market_cycle(d, daily_regime(d), None, False)
        ic = ict_analysis(d, info)
        lv = (ic.get('choch') or {}).get('level') or (ic.get('sweep') or {}).get('choch_level')
        return float(lv) if lv else None
    except Exception:
        return None


def _position_plan_valid(df, r, ict, lad, avg_px, qty, bought, my_stop, rate, equity, entry_date):
    """'검증된 규칙' 모드: 손절·본절·트레일링만으로 판단 (백테스트와 1:1). 꺾임 경고·구조 붕괴는 참고 문구로만 보여 줌"""
    info, px, lc, atr = r['info'], r['px'], r['last_close'], r['atr']
    L = info['levels']
    risk = avg_px - my_stop if my_stop < avg_px else None
    chl0 = signal_choch_level(df, entry_date) if entry_date is not None else None
    chl = chl0 or ((ict or {}).get('choch') or {}).get('level') or ((ict or {}).get('sweep') or {}).get('choch_level')
    if not chl0 and not chl and lad and not lad.get('err'):
        r2 = next((x for x in lad['rows'] if x['n'] == 2), None)
        chl = r2['price'] / rate if r2 else None
    if chl and chl > avg_px:
        be_line, be_src = float(chl), "돌파선(CHoCH · 매수 당시)" if chl0 else "돌파선(CHoCH)"
    elif risk:
        be_line, be_src = avg_px + risk, "평단 + 1R(손절폭만큼 위)"
    else:
        be_line, be_src = None, "-"
    exact = entry_date is not None and be_line is not None
    if exact:
        vx = validated_exit(df, entry_date, avg_px, my_stop, be_line)
    else:                                                  # 매수일을 모르면 오늘 봉만으로 근사
        be_now = bool(be_line and lc >= be_line)
        sl0 = max(my_stop, avg_px) if be_now else my_stop
        if be_now and r['trail']:
            sl0 = max(sl0, r['trail'])
        vx = dict(state="HOLD", be=be_now, sl=sl0, be_time=None)
    stop, be_hit = float(vx['sl']), bool(vx['be'])
    intraday = (not be_hit) or stop <= avg_px
    if not be_hit:
        stop_kind = "내 손절가 (장중 스탑)"
    elif stop <= avg_px + 1e-12:
        stop_kind = "본절(평단가) · 장중 스탑"
    else:
        stop_kind = f"트레일링 (최근 {EXIT_TRAIL_N}봉 최고가 − {EXIT_TRAIL_ATR:g} ATR, 올리기만) · 종가 기준"
    reasons, action, add_row = [], "HOLD", None
    st_ = vx['state']
    if st_ in ("STOPPED", "STOPPED_BE"):
        action = "STOP" if st_ == "STOPPED" else "EXIT"
        reasons.append(f"{_tdate(vx['hit_time'])}에 장중 저가가 손절가 {_fmt_price(stop)}에 닿았습니다. 스탑 주문이 체결되지 않았다면 지금 전량 매도합니다.")
    elif st_ == "EXIT":
        action = "EXIT"
        reasons.append(f"{_tdate(vx['hit_time'])} 종가가 트레일링 손절선 {_fmt_price(stop)} 아래로 마감했습니다 → "
                       + ("이미 다음 날 시가에 팔았어야 합니다. 지금 전량 매도합니다." if vx.get('late') else "다음 날 시가에 전량 매도합니다."))
    elif not exact and lc < stop:
        action = "STOP" if stop < avg_px else "EXIT"
        reasons.append(f"종가 {_fmt_price(lc)}가 손절선 {_fmt_price(stop)} 아래입니다. 전량 매도합니다.")
    else:
        if not be_hit:
            reasons.append(f"손절가 위에서 정상 보유 중입니다. 손절가에 장중 스탑 주문을 걸어 두고, 종가가 {_fmt_price(be_line) if be_line else '돌파선'}"
                           " 위로 마감하면 손절가를 평단가로 올립니다.")
        elif intraday:
            reasons.append("본절 이동 완료 — 평단가에 장중 스탑을 걸어 두고, 트레일링이 평단보다 올라오면 종가 기준으로 관리합니다.")
        else:
            reasons.append(f"추세 추종 중 — 종가가 {_fmt_price(stop)} 아래로 마감하는 날, 다음 날 시가에 전량 매도합니다. 그 전에는 팔지 않습니다.")
        if exact and vx.get('be_time') is not None and len(df) and _tdate(vx['be_time']) == _tdate(closed_bars(df)['time'].iloc[-1]):
            reasons.insert(0, f"⬆️ 오늘 본전 이동 조건이 됐습니다 → 손절 조건주문을 평단가 {_fmt_price(avg_px)}로 올리세요.")
    if not exact:
        reasons.append("ℹ️ '첫 매수일'을 넣으면 매수 후 지나온 봉을 모두 따라가 백테스트와 똑같은 손절선을 계산합니다 (지금은 오늘 봉만으로 근사).")
    warn = r['hard'] + r['soft']
    if warn and action in ("HOLD", "ADD"):
        reasons.append("참고 경고(매도 판단에는 쓰지 않음 · 검증 안 됨): " + " · ".join(warn))
    loss = (stop - avg_px) * qty
    return dict(r=r, ict=ict, lad=lad, action=action, reasons=reasons, stop=stop, stop_kind=stop_kind,
                dist=(stop / px - 1), loss=loss, loss_krw=loss * rate, loss_pct=loss * rate / equity * 100,
                tp=None, tp_label="-", trail=r['trail'], add_row=add_row, px=px, last_close=lc,
                pnl=(px - avg_px) * qty, pnl_pct=(px / avg_px - 1) * 100, be_line=be_line, be_hit=be_hit, be_src=be_src,
                trend=False, valid=True, intraday=intraday, exact=exact, vx=vx, risk=risk)


def position_plan(df, avg_px, qty, bought, tp1_done, my_stop, qty_dec=0, equity=10_000_000.0, rate=1.0, exit_mode="valid",
                  entry_date=None):
    """
    보유 종목 하나의 '지금 할 일'과 손절가 (가격은 종목 통화, 손실 금액은 원화 환산도 함께)
      bought   : 0 = 사다리와 무관, 1·2·3 = 사다리 몇 차까지 샀는지
      tp1_done : 1차 익절(50%)을 이미 했는지
      my_stop  : 매수할 때 정한 손절가 (내리지 않음)
    손절가 단계: 1차 익절 전 = 내 손절가 → 1차 익절 후 = max(내 손절가, 평단가(본절), 트레일링)
    판단 순서: 손절 → 전량 매도 → 절반 익절 → 1차 익절 → 추가 매수 → 주의 → 보유
    """
    r = sell_analysis(df, avg_px, qty, qty_dec)
    info = r['info']
    ict = ict_analysis(df, info)
    lad = ict_ladder(info, ict, equity, rate, qty_dec)
    px, lc, atr = r['px'], r['last_close'], r['atr']
    L = info['levels']
    if exit_mode == "valid":
        return _position_plan_valid(df, r, ict, lad, avg_px, qty, bought, my_stop, rate, equity, entry_date)
    # 1차 익절 목표: 평단 + 2R(R = 평단 − 내 손절가) 이상에 있는 첫 저항, 없으면 평단 + 2R
    risk = avg_px - my_stop if my_stop < avg_px else (atr or avg_px * 0.05)
    floor_tp = avg_px + POS_TP1_R * risk
    cands = sorted((v, lab) for lab, v in (L.get('resistances') or []) if v is not None and np.isfinite(v) and v >= floor_tp)
    tp_hold, tp_lab = cands[0] if cands else (floor_tp, f"손익비 {POS_TP1_R:g}R")
    trail = r['trail']
    trend = exit_mode == "trend"
    be_line, be_hit = None, False
    if trend and bought:
        chl = ((ict or {}).get('choch') or {}).get('level') or ((ict or {}).get('sweep') or {}).get('choch_level')
        if not chl and lad and not lad.get('err'):
            r2 = next((x for x in lad['rows'] if x['n'] == 2), None)
            chl = r2['price'] / rate if r2 else None
        if not chl and L.get('ibsl') and atr and L['ibsl'] <= avg_px + 4 * atr:
            chl = L['ibsl']
        be_line = chl if (chl and chl > avg_px) else None
        be_hit = bool(be_line and lc >= be_line)
        tp_hold = None                                   # 추세 모드는 목표가 익절 없음
    if bought == 0:                      # 사다리와 무관: 기존 매도 규칙(트레일링 · 구조 붕괴)
        cands2 = [(my_stop, "내 손절가")] + ([(trail, "트레일링")] if trail else [])
        stop, stop_kind = max(cands2, key=lambda x: x[0])
        tp_hold = None
    elif tp1_done or be_hit:
        cands = [(my_stop, "내 손절가"), (avg_px, "본절(평단가)")] + ([(trail, "트레일링")] if (trail and trail < lc) else [])
        stop, stop_kind = max(cands, key=lambda x: x[0])
    else:
        stop, stop_kind = my_stop, "내 손절가 (매수 때 정한 값)"
    one_unit = qty_dec == 0 and qty < 2
    reasons, action, add_row = [], "HOLD", None
    if lc < stop:
        action = "STOP" if stop < avg_px else "EXIT"
        reasons.append(f"종가 {_fmt_price(lc)}가 손절가 {_fmt_price(stop)}({stop_kind}) 아래로 마감했습니다. 다음 봉에 전량 매도합니다.")
    elif r['hard'] and (tp1_done or bought == 0 or be_hit):
        action = "EXIT"
        reasons += r['hard'] + (["상승 추세가 꺾였습니다 — 남은 물량을 모두 정리합니다."] if trend else [])
    elif not tp1_done and len(r['soft']) >= 2 and one_unit:
        action = "CAUTION"
        reasons += r['soft']
        if trail and trail < lc and trail > stop:
            stop, stop_kind = trail, "트레일링 (1주라 나눠 팔 수 없어 손절선을 올림)"
        reasons.append("추세 꺾임 경고가 2개 이상이지만 1주라 나눠 팔 수 없습니다 → 손절선을 트레일링까지 올리고, 구조가 무너지면 전량 매도합니다.")
    elif not tp1_done and len(r['soft']) >= 2:
        action = "HALF"
        reasons += r['soft'] + (["추세 꺾임 경고가 2개 이상입니다 — 절반을 팔고, 나머지는 구조가 무너질 때까지 들고 갑니다."] if trend else [])
    elif not tp1_done and tp_hold and px >= tp_hold:
        action = "TP1"
        reasons.append(f"1차 익절가 {_fmt_price(tp_hold)}({tp_lab})에 도달했습니다. 절반을 팔고 남은 물량의 손절가를 평단가 이상으로 올리세요.")
    else:
        if bought in (1, 2) and lad and not lad.get('err'):
            add_row = next((x for x in lad['rows'] if x['n'] == bought + 1 and x['status'] == "지금"), None)
        if add_row and px > stop:
            action = "ADD"
            reasons.append(f"사다리 {add_row['n']}차 조건이 지금 충족됐습니다. 손절가는 그대로 두고 {add_row['n']}차를 추가합니다.")
        elif r['soft']:
            action = "CAUTION"
            reasons += r['soft']
            reasons.append("징후가 하나뿐이라 아직 팔지 않고, 손절가를 지키며 지켜봅니다.")
        else:
            reasons.append("손절가 위에서 정상 보유 중입니다. 손절 주문을 걸어 둔 채 기다립니다.")
    if r['hard'] and action not in ("STOP", "EXIT"):
        reasons.append("⚠️ " + " ".join(r['hard']) + " — 다만 추세 확인(본절 이동) 전에는 '내 손절가'를 기준으로 판단합니다.")
    if trend and bought and be_line and not be_hit and action in ("HOLD", "CAUTION", "ADD"):
        reasons.append(f"종가가 {_fmt_price(be_line)}(돌파선) 위로 올라서면 손절가를 평단가(본절) 이상으로 올립니다.")
    loss = (stop - avg_px) * qty
    return dict(r=r, ict=ict, lad=lad, action=action, reasons=reasons, stop=stop, stop_kind=stop_kind,
                dist=(stop / px - 1), loss=loss, loss_krw=loss * rate, loss_pct=loss * rate / equity * 100,
                tp=tp_hold, tp_label=tp_lab, trail=trail, add_row=add_row, px=px, last_close=lc,
                trend=trend, be_line=be_line, be_hit=be_hit,
                pnl=(px - avg_px) * qty, pnl_pct=(px / avg_px - 1) * 100)


# ==========================================
# 🔎 스크리너: 종목 목록 (섹터별 대표 종목 · 직접 고쳐 쓰세요)
# ==========================================
SCREEN_UNIVERSE = {
    "🇰🇷 국내 (KOSPI)": {
        "반도체": [("005930.KS", "삼성전자"), ("000660.KS", "SK하이닉스"), ("042700.KS", "한미반도체"), ("009150.KS", "삼성전기"), ("000990.KS", "DB하이텍")],
        "2차전지": [("373220.KS", "LG에너지솔루션"), ("006400.KS", "삼성SDI"), ("005490.KS", "POSCO홀딩스"), ("051910.KS", "LG화학"), ("003670.KS", "포스코퓨처엠")],
        "방산·항공우주": [("012450.KS", "한화에어로스페이스"), ("047810.KS", "한국항공우주"), ("064350.KS", "현대로템"), ("079550.KS", "LIG넥스원"), ("272210.KS", "한화시스템")],
        "조선": [("009540.KS", "HD한국조선해양"), ("329180.KS", "HD현대중공업"), ("042660.KS", "한화오션"), ("010140.KS", "삼성중공업"), ("443060.KS", "HD현대마린솔루션")],
        "전력기기": [("267260.KS", "HD현대일렉트릭"), ("010120.KS", "LS ELECTRIC"), ("298040.KS", "효성중공업"), ("034020.KS", "두산에너빌리티"), ("006260.KS", "LS")],
        "원전·유틸리티": [("015760.KS", "한국전력"), ("052690.KS", "한전기술"), ("051600.KS", "한전KPS"), ("000720.KS", "현대건설"), ("036460.KS", "한국가스공사")],
        "자동차": [("005380.KS", "현대차"), ("000270.KS", "기아"), ("012330.KS", "현대모비스"), ("204320.KS", "HL만도"), ("086280.KS", "현대글로비스")],
        "바이오": [("207940.KS", "삼성바이오로직스"), ("068270.KS", "셀트리온"), ("000100.KS", "유한양행"), ("326030.KS", "SK바이오팜"), ("128940.KS", "한미약품")],
        "인터넷·게임": [("035420.KS", "NAVER"), ("035720.KS", "카카오"), ("259960.KS", "크래프톤"), ("036570.KS", "엔씨소프트"), ("251270.KS", "넷마블")],
        "금융": [("105560.KS", "KB금융"), ("055550.KS", "신한지주"), ("086790.KS", "하나금융지주"), ("316140.KS", "우리금융지주"), ("138040.KS", "메리츠금융지주")],
    },
    "🇺🇸 미국": {
        "빅테크": [("AAPL", "애플"), ("MSFT", "마이크로소프트"), ("GOOGL", "알파벳"), ("AMZN", "아마존"), ("META", "메타")],
        "반도체·AI": [("NVDA", "엔비디아"), ("AVGO", "브로드컴"), ("TSM", "TSMC"), ("AMD", "AMD"), ("MU", "마이크론")],
        "소프트웨어·AI": [("PLTR", "팔란티어"), ("ORCL", "오라클"), ("CRM", "세일즈포스"), ("NOW", "서비스나우"), ("ADBE", "어도비")],
        "사이버보안": [("CRWD", "크라우드스트라이크"), ("PANW", "팔로알토"), ("FTNT", "포티넷"), ("ZS", "지스케일러"), ("NET", "클라우드플레어")],
        "방산": [("LMT", "록히드마틴"), ("RTX", "RTX"), ("NOC", "노스롭그루먼"), ("GD", "제너럴다이내믹스"), ("LHX", "L3해리스")],
        "항공우주·우주": [("GE", "GE에어로스페이스"), ("BA", "보잉"), ("HWM", "하우멧"), ("RKLB", "로켓랩"), ("ASTS", "AST스페이스모바일"),
                    ("SPCX", "스페이스X")],
        "전력·원전": [("GEV", "GE버노바"), ("CEG", "컨스텔레이션"), ("VST", "비스트라"), ("NEE", "넥스트에라"), ("OKLO", "오클로")],
        "금융": [("JPM", "JP모건"), ("V", "비자"), ("MA", "마스터카드"), ("BAC", "뱅크오브아메리카"), ("GS", "골드만삭스")],
        "헬스케어": [("LLY", "일라이릴리"), ("UNH", "유나이티드헬스"), ("JNJ", "존슨앤존슨"), ("ABBV", "애브비"), ("MRK", "머크")],
        "에너지": [("XOM", "엑슨모빌"), ("CVX", "쉐브론"), ("COP", "코노코필립스"), ("SLB", "SLB"), ("EOG", "EOG")],
        "소비·모빌리티": [("TSLA", "테슬라"), ("COST", "코스트코"), ("WMT", "월마트"), ("HD", "홈디포"), ("UBER", "우버")],
        "ETF·지수": [("SPY", "S&P500"), ("QQQ", "나스닥100"), ("DIA", "다우"), ("IWM", "러셀2000"), ("VTI", "미국 전체")],
        "ETF·레버리지(3x)": [("SOXL", "반도체 3x"), ("TQQQ", "나스닥 3x"), ("UPRO", "S&P500 3x"), ("TECL", "기술주 3x"), ("TNA", "러셀2000 3x")],
        "ETF·섹터테마": [("SOXX", "반도체"), ("SMH", "반도체(반에크)"), ("ITA", "항공우주·방산"), ("XLE", "에너지"), ("ARKK", "혁신기술"),
                       ("XLK", "기술주"), ("XLF", "금융"), ("XLV", "헬스케어")],
        "ETF·배당채권금": [("SCHD", "배당성장"), ("JEPI", "커버드콜 S&P"), ("JEPQ", "커버드콜 나스닥"), ("VYM", "고배당"), ("VTV", "가치주"),
                        ("TLT", "미국채 20년+"), ("IEF", "미국채 7-10년"), ("GLD", "금")],
    },
    "🪙 코인": {
        "대장·메이저 알트": [("BTC/USDT", "비트코인"), ("ETH/USDT", "이더리움"), ("BNB/USDT", "BNB"), ("SOL/USDT", "솔라나"), ("XRP/USDT", "리플"),
                         ("DOGE/USDT", "도지코인"), ("ADA/USDT", "에이다"), ("TRX/USDT", "트론"), ("LINK/USDT", "체인링크"), ("AVAX/USDT", "아발란체")],
    },
}
# 실전 대상: v1.0 견고성 검증(2026-11-08, 처음 보는 100종목 포함)에서 엣지가 확인된 국내·미국 개별주만.
# ETF(두 번의 검증 모두 엣지 없음) · 레버리지 ETF · 코인(약함) · 원자재(표본 적음) 신호는 참고용으로만 표시
REF_ETF = {"SPY", "QQQ", "DIA", "IWM", "VTI", "VOO", "IVV", "SOXX", "SMH", "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP",
           "SCHD", "VYM", "VTV", "VUG", "TLT", "IEF", "SHY", "GLD", "SLV", "ITA", "ARKK", "JEPI", "JEPQ", "KWEB", "EEM", "EFA"}
LEV_ETF = {"SOXL", "TQQQ", "UPRO", "TECL", "TNA", "SPXL", "SQQQ", "SOXS", "LABU", "FNGU", "BULZ", "NVDL", "TSLL", "UDOW"}


# ==========================================
# 📚 확장 종목 (universe.csv) — 토스증권처럼 넓게: S&P 500 · 나스닥 100 · 코스피 200 (+ 인기 종목)
#   만들기: backtest/build_universe.py → 저장소 맨 위(app.py 옆)에 universe.csv 올리기. 파일이 없으면 위 기본 목록만 씀
#   실전 대상 여부: 확장 종목은 backtest/oos_validate.py(처음 보는 종목 검증)를 통과한 시장만 EXPANDED_LIVE에 넣음
# ==========================================
UNIVERSE_FILE = "universe.csv"
EXPANDED_LIVE = set()          # 검증 통과 후 {"KR"} · {"US"} · {"KR", "US"} 로 바꾸기 (그 전엔 확장 종목 신호는 참고용)
UNI_MARKET = {"KR": "🇰🇷 국내 (KOSPI)", "US": "🇺🇸 미국"}
CORE_TICKERS = {t for mk in UNI_MARKET.values() for items in SCREEN_UNIVERSE.get(mk, {}).values() for t, _ in items}


def _universe_path():
    cands = []
    f = globals().get("__file__")
    if f:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(f)), UNIVERSE_FILE))
    cands += [os.path.join(os.getcwd(), UNIVERSE_FILE), os.path.join(os.getcwd(), "..", UNIVERSE_FILE)]
    return next((p for p in cands if os.path.isfile(p)), None)


def load_expanded_universe(uni):
    """universe.csv(market,ticker,name,sector)를 SCREEN_UNIVERSE에 더함. 기본 목록에 있는 종목은 기본 섹터를 유지.
    반환: {티커: 'KR'|'US'} (새로 더한 종목만)"""
    p = _universe_path()
    if not p:
        return {}
    try:
        u = pd.read_csv(p, dtype=str, encoding="utf-8-sig").fillna("")
    except Exception:
        return {}
    have = {t for g in uni.values() for items in g.values() for t, _ in items}
    added = {}
    for r in u.to_dict("records"):
        code = str(r.get("market", "")).strip().upper()
        mk = UNI_MARKET.get(code)
        t = str(r.get("ticker", "")).strip().upper()
        if not mk or not t or t in have:
            continue
        sec = str(r.get("sector", "")).strip() or "기타"
        uni[mk].setdefault(sec, []).append((t, str(r.get("name", "")).strip() or t))
        have.add(t)
        added[t] = code
    for mk in UNI_MARKET.values():                     # ETF 묶음은 맨 뒤로
        g = uni.get(mk, {})
        uni[mk] = {k: v for k, v in g.items() if not k.startswith("ETF")} | {k: v for k, v in g.items() if k.startswith("ETF")}
    return added


EXPANDED = load_expanded_universe(SCREEN_UNIVERSE)
TICKER_SECTOR = {str(t).upper(): sec for groups in SCREEN_UNIVERSE.values() for sec, items in groups.items() for t, _ in items}



# ==========================================
# 🌐 종목 고르는 칸에 더하는 S&P500 · 코스피200 종목 (기존 섹터에 합침 · 전 종목 스캔에는 넣지 않음: 화면 속도 유지)
#   S&P500: GitHub datasets(위키백과 기준, 수시 갱신)에서 7일마다 새로 받고, 실패하면 앱 내장 목록(2026-12-04 편입분까지) 사용
#   코스피200: 네이버 증권(모바일) 편입종목 자료를 7일마다 받음, 실패하면 앱 내장 목록 (예전 finance.naver.com 주소는 없어짐)
# ==========================================
SP500_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
KOSPI200_URL = "https://m.stock.naver.com/api/index/KPI200/enrollStocks?page={p}&pageSize=60"
def us_theme(sector, sub):
    """GICS 섹터·세부 업종 → 앱 섹터 이름 (기본 목록의 섹터 이름을 그대로 쓰고, 없는 것만 새로 만듦)"""
    sec, x = str(sector), str(sub).lower()
    if "semiconductor" in x:
        return "반도체·AI"
    if "aerospace" in x:
        return "방산"
    if sec == "Information Technology":
        return "소프트웨어·AI" if ("software" in x or "internet services" in x) else "IT 하드웨어·서비스"
    if sec == "Utilities":
        return "유틸리티 (가스·수도)" if ("gas" in x or "water" in x) else "전력·원전"
    return {"Financials": "금융", "Health Care": "헬스케어", "Energy": "에너지", "Industrials": "산업재·운송", "Materials": "소재·화학",
            "Real Estate": "부동산·리츠", "Consumer Discretionary": "소비·모빌리티", "Consumer Staples": "필수소비재 (식품·생활)",
            "Communication Services": "통신·미디어"}.get(sec, "기타")


# 코스피200 (기본 50종목 외 150종목) 섹터별 "코드 이름" — 2026-12-26 네이버 목록 기준, 섹터 안은 시가총액 큰 순.
#   실제 편입 여부와 순서는 네이버 목록을 받으면 그쪽을 따르고, 섹터는 항상 이 표를 씀 (표에 없는 새 종목은 '기타' → 여기에 한 줄 추가)
KR_EMBED = """반도체|402340 SK스퀘어,007660 이수페타시스,353200 대덕전자
2차전지|096770 SK이노베이션,066970 엘앤에프,450080 에코프로머티,006110 삼아알미늄
방산·항공우주|103140 풍산
조선|267250 HD현대,082740 한화엔진,071970 HD현대마린엔진,017960 한국카본
전력기기|000500 가온전선,062040 산일전기,001440 대한전선,103590 일진전기,336260 두산퓨얼셀,112610 씨에스윈드
자동차|161390 한국타이어앤테크놀로지,018880 한온시스템,007340 DN오토모티브,005850 에스엘,011210 현대위아,073240 금호타이어
바이오|0126Z0 삼성에피스홀딩스,008930 한미사이언스,009420 한올바이오파마,302440 SK바이오사이언스,457190 이수스페셜티케미컬,006280 녹십자,069620 대웅제약,003090 대웅,185750 종근당,137310 에스디바이오센서
인터넷·게임|352820 하이브,377300 카카오페이,192080 더블유게임즈
금융|032830 삼성생명,000810 삼성화재,024110 기업은행,006800 미래에셋증권,005830 DB손해보험,323410 카카오뱅크,005940 NH투자증권,071050 한국금융지주,016360 삼성증권,039490 키움증권,029780 삼성카드,175330 JB금융지주,138930 BNK금융지주,001450 현대해상,088350 한화생명,031210 서울보증보험,139130 iM금융지주
IT·전자·로봇|066570 LG전자,018260 삼성에스디에스,307950 현대오토에버,064400 LG씨엔에스,011070 LG이노텍,022100 포스코DX,454910 두산로보틱스,034220 LG디스플레이
화장품·패션|278470 에이피알,090430 아모레퍼시픽,192820 코스맥스,051900 LG생활건강,111770 영원무역,161890 한국콜마,383220 F&F,009970 영원무역홀딩스,002790 아모레퍼시픽홀딩스,081660 미스토홀딩스,483650 달바글로벌
음식료·담배|033780 KT&G,003230 삼양식품,271560 오리온,097950 CJ제일제당,026960 동서,004370 농심,006040 동원산업,001800 오리온홀딩스,280360 롯데웰푸드,007310 오뚜기,000080 하이트진로,005300 롯데칠성
유통·생활·레저|021240 코웨이,012750 에스원,035250 강원랜드,004170 신세계,282330 BGF리테일,023530 롯데쇼핑,139480 이마트,007070 GS리테일,069960 현대백화점,008770 호텔신라,001740 SK네트웍스,034230 파라다이스
화학·정유|010950 S-Oil,009830 한화솔루션,002380 KCC,010060 OCI홀딩스,011790 SKC,011780 금호석유화학,011170 롯데케미칼,014680 한솔케미칼,298020 효성티앤씨,003240 태광산업,120110 코오롱인더,093370 후성,004000 롯데정밀화학,298050 HS효성첨단소재,285130 SK케미칼,268280 미원에스씨,002840 미원상사,002960 한국쉘석유,178920 PI첨단소재
철강·소재|010130 고려아연,047050 포스코인터내셔널,004020 현대제철,001430 세아베스틸지주,300720 한일시멘트,014820 동원시스템즈,003030 세아제강지주
건설·기계|028260 삼성물산,028050 삼성E&A,047040 대우건설,241560 두산밥캣,267270 HD건설기계,017800 현대엘리베이터,375500 DL이앤씨
운송·물류|011200 HMM,180640 한진칼,003490 대한항공,028670 팬오션,000120 CJ대한통운
통신·미디어|017670 SK텔레콤,030200 KT,032640 LG유플러스,030000 제일기획
지주·기타|034730 SK,003550 LG,000150 두산,078930 GS,000880 한화,001040 CJ,004990 롯데지주,004800 효성,005440 현대지에프홀딩스,000240 한국앤컴퍼니,000210 DL"""
# 코스피200에서 빠져 위 표에서 지운 종목 — 직접 입력해 볼 때 예전처럼 '참고용'으로 표시하려고 코드만 남겨 둠
KR_REMOVED = "108320 020150 484870 017390 003850 181710 462870 003690 489790 005180 294870 001120".split()
SP500_EMBED = """MMM|3M|산업재·운송
AOS|A. O. Smith|산업재·운송
ABT|애보트|헬스케어
ABBV|애브비|헬스케어
ACN|액센츄어|IT 하드웨어·서비스
ADBE|어도비|소프트웨어·AI
AMD|AMD|반도체·AI
AFL|Aflac|금융
A|Agilent Technologies|헬스케어
APD|에어프로덕츠|소재·화학
ABNB|에어비앤비|소비·모빌리티
AKAM|Akamai Technologies|소프트웨어·AI
ALB|Albemarle Corporation|소재·화학
ARE|Alexandria Real Estate Equities|부동산·리츠
ALGN|Align Technology|헬스케어
ALLE|Allegion|산업재·운송
LNT|Alliant Energy|전력·원전
ALL|Allstate|금융
GOOGL|알파벳 A|통신·미디어
GOOG|Alphabet Inc. (Class C)|통신·미디어
MO|알트리아|필수소비재 (식품·생활)
AMZN|아마존|소비·모빌리티
AMCR|Amcor|소재·화학
AEE|Ameren|전력·원전
AEP|아메리칸일렉트릭파워|전력·원전
AXP|아메리칸익스프레스|금융
AIG|AIG|금융
AMT|아메리칸타워|부동산·리츠
AWK|아메리칸워터웍스|유틸리티 (가스·수도)
AMP|Ameriprise Financial|금융
AME|Ametek|산업재·운송
AMGN|암젠|헬스케어
APH|암페놀|IT 하드웨어·서비스
ADI|아날로그디바이스|반도체·AI
AON|Aon plc|금융
APA|APA Corporation|에너지
APO|아폴로|금융
AAPL|애플|IT 하드웨어·서비스
AMAT|어플라이드머티리얼즈|반도체·AI
APP|앱러빈|소프트웨어·AI
APTV|Aptiv|소비·모빌리티
ACGL|Arch Capital Group|금융
ADM|Archer Daniels Midland|필수소비재 (식품·생활)
ARES|Ares Management|금융
ANET|아리스타네트웍스|IT 하드웨어·서비스
AJG|Arthur J. Gallagher & Co.|금융
AIZ|Assurant|금융
T|AT&T|통신·미디어
ATO|애트모스에너지|유틸리티 (가스·수도)
ADSK|오토데스크|소프트웨어·AI
ADP|ADP|산업재·운송
AZO|오토존|소비·모빌리티
AVY|Avery Dennison|소재·화학
AXON|액손|방산
BKR|Baker Hughes|에너지
BALL|Ball Corporation|소재·화학
BAC|뱅크오브아메리카|금융
BAX|Baxter International|헬스케어
BDX|Becton Dickinson|헬스케어
BRK-B|버크셔해서웨이 B|금융
BBY|베스트바이|소비·모빌리티
BIIB|바이오젠|헬스케어
BLK|블랙록|금융
BX|블랙스톤|금융
XYZ|Block, Inc.|금융
BE|블룸에너지|산업재·운송
BNY|BNY Mellon|금융
BA|보잉|방산
BKNG|부킹홀딩스|소비·모빌리티
BSX|보스턴사이언티픽|헬스케어
BMY|브리스톨마이어스스퀴브|헬스케어
AVGO|브로드컴|반도체·AI
BR|Broadridge Financial Solutions|산업재·운송
BRO|Brown & Brown|금융
BF-B|Brown–Forman|필수소비재 (식품·생활)
BG|Bunge Global|필수소비재 (식품·생활)
BXP|BXP, Inc.|부동산·리츠
CHRW|C.H. Robinson|산업재·운송
CDNS|케이던스|소프트웨어·AI
CPT|Camden Property Trust|부동산·리츠
COF|캐피털원|금융
CAH|Cardinal Health|헬스케어
CCL|카니발|소비·모빌리티
CARR|Carrier Global|산업재·운송
CVNA|Carvana|소비·모빌리티
CASY|Casey's|필수소비재 (식품·생활)
CAT|캐터필러|산업재·운송
CBOE|Cboe Global Markets|금융
CBRE|CBRE|부동산·리츠
CDW|CDW Corporation|IT 하드웨어·서비스
COR|Cencora|헬스케어
CNC|Centene Corporation|헬스케어
CNP|CenterPoint Energy|전력·원전
CF|CF Industries|소재·화학
CRL|Charles River Laboratories|헬스케어
SCHW|찰스슈왑|금융
CHTR|차터커뮤니케이션스|통신·미디어
CVX|쉐브론|에너지
CMG|치폴레|소비·모빌리티
CB|처브|금융
CHD|Church & Dwight|필수소비재 (식품·생활)
CIEN|Ciena|IT 하드웨어·서비스
CI|시그나|헬스케어
CINF|Cincinnati Financial|금융
CTAS|Cintas|산업재·운송
CSCO|시스코|IT 하드웨어·서비스
C|씨티그룹|금융
CFG|Citizens Financial Group|금융
CLX|클로락스|필수소비재 (식품·생활)
CME|CME그룹|금융
CMS|CMS Energy|전력·원전
KO|코카콜라|필수소비재 (식품·생활)
CTSH|Cognizant|IT 하드웨어·서비스
COHR|Coherent Corp.|IT 하드웨어·서비스
COIN|코인베이스|금융
CL|콜게이트|필수소비재 (식품·생활)
CMCSA|컴캐스트|통신·미디어
FIX|Comfort Systems USA|산업재·운송
COP|ConocoPhillips|에너지
ED|Consolidated Edison|전력·원전
STZ|컨스텔레이션브랜즈|필수소비재 (식품·생활)
CEG|컨스텔레이션에너지|전력·원전
COO|Cooper Companies (The)|헬스케어
CPRT|Copart|산업재·운송
GLW|코닝|IT 하드웨어·서비스
CPAY|Corpay|금융
CSGP|CoStar Group|부동산·리츠
COST|코스트코|필수소비재 (식품·생활)
CRH|CRH|소재·화학
CRWD|크라우드스트라이크|사이버보안
CCI|크라운캐슬|부동산·리츠
CSX|CSX|산업재·운송
CMI|Cummins|산업재·운송
CVS|CVS헬스|헬스케어
DHR|다나허|헬스케어
DRI|Darden Restaurants|소비·모빌리티
DDOG|데이터독|소프트웨어·AI
DVA|DaVita|헬스케어
DECK|Deckers Brands|소비·모빌리티
DE|디어|산업재·운송
DELL|델|IT 하드웨어·서비스
DAL|델타항공|산업재·운송
DVN|Devon Energy|에너지
DXCM|덱스컴|헬스케어
FANG|Diamondback Energy|에너지
DLR|디지털리얼티|부동산·리츠
DG|달러제너럴|필수소비재 (식품·생활)
DLTR|Dollar Tree|필수소비재 (식품·생활)
D|도미니언에너지|전력·원전
DPZ|도미노피자|소비·모빌리티
DASH|도어대시|소비·모빌리티
DOV|Dover Corporation|산업재·운송
DOW|다우|소재·화학
DHI|D. R. Horton|소비·모빌리티
DTE|DTE Energy|전력·원전
DUK|듀크에너지|전력·원전
DD|듀폰|산업재·운송
ETN|이튼|산업재·운송
EBAY|이베이|소비·모빌리티
ECHO|EchoStar|통신·미디어
ECL|에코랩|소재·화학
EIX|Edison International|전력·원전
EW|Edwards Lifesciences|헬스케어
ELV|엘레반스헬스|헬스케어
EME|Emcor|산업재·운송
EMR|에머슨|산업재·운송
ETR|Entergy|전력·원전
EOG|EOG Resources|에너지
EQT|EQT Corporation|에너지
EFX|Equifax|산업재·운송
EQIX|에퀴닉스|부동산·리츠
ERIE|Erie Indemnity|금융
ESS|Essex Property Trust|부동산·리츠
EL|에스티로더|필수소비재 (식품·생활)
EG|Everest Group|금융
EVRG|Evergy|전력·원전
P|Everpure|IT 하드웨어·서비스
ES|Eversource Energy|전력·원전
EXC|엑셀론|전력·원전
EXE|Expand Energy|에너지
EXPE|Expedia Group|소비·모빌리티
EXPD|Expeditors International|산업재·운송
EXR|Extra Space Storage|부동산·리츠
XOM|엑슨모빌|에너지
FFIV|F5, Inc.|IT 하드웨어·서비스
FDS|FactSet|금융
FICO|Fair Isaac|소프트웨어·AI
FAST|Fastenal|산업재·운송
FRT|Federal Realty Investment Trust|부동산·리츠
FDX|페덱스|산업재·운송
FDXF|FedEx Freight|산업재·운송
FERG|Ferguson Enterprises|산업재·운송
FIS|Fidelity National Information Services|금융
FITB|Fifth Third Bancorp|금융
FSLR|퍼스트솔라|반도체·AI
FE|FirstEnergy|전력·원전
FISV|Fiserv|금융
FLEX|Flex Ltd.|IT 하드웨어·서비스
F|포드|소비·모빌리티
FTNT|포티넷|사이버보안
FTV|Fortive|산업재·운송
FOXA|폭스 A|통신·미디어
FOX|Fox Corporation (Class B)|통신·미디어
BEN|Franklin Resources|금융
FCX|프리포트맥모란|소재·화학
GRMN|Garmin|소비·모빌리티
IT|Gartner|IT 하드웨어·서비스
GE|GE에어로스페이스|방산
GEHC|GE HealthCare|헬스케어
GEV|GE버노바|산업재·운송
GEN|젠디지털|사이버보안
GNRC|Generac|산업재·운송
GD|제너럴다이내믹스|방산
GIS|제너럴밀스|필수소비재 (식품·생활)
GM|제너럴모터스|소비·모빌리티
GPC|Genuine Parts Company|소비·모빌리티
GILD|길리어드|헬스케어
GPN|Global Payments|금융
GL|Globe Life|금융
GDDY|GoDaddy|소프트웨어·AI
GS|골드만삭스|금융
HAL|할리버튼|에너지
HIG|Hartford (The)|금융
HAS|Hasbro|소비·모빌리티
HCA|HCA헬스케어|헬스케어
DOC|Healthpeak Properties|부동산·리츠
HSIC|Henry Schein|헬스케어
HSY|허쉬|필수소비재 (식품·생활)
HPE|HPE|IT 하드웨어·서비스
HLT|힐튼|소비·모빌리티
HD|홈디포|소비·모빌리티
HONA|하니웰에어로스페이스|방산
HON|하니웰|산업재·운송
HRL|Hormel Foods|필수소비재 (식품·생활)
HST|Host Hotels & Resorts|부동산·리츠
HWM|Howmet Aerospace|방산
HPQ|HP|IT 하드웨어·서비스
HUBB|Hubbell Incorporated|산업재·운송
HUM|휴매나|헬스케어
HBAN|Huntington Bancshares|금융
HII|헌팅턴잉걸스|방산
IBM|IBM|IT 하드웨어·서비스
IEX|IDEX Corporation|산업재·운송
IDXX|Idexx Laboratories|헬스케어
ITW|일리노이툴웍스|산업재·운송
ILMN|일루미나|헬스케어
INCY|Incyte|헬스케어
IR|Ingersoll Rand|산업재·운송
PODD|Insulet Corporation|헬스케어
INTC|인텔|반도체·AI
IBKR|Interactive Brokers|금융
ICE|Intercontinental Exchange|금융
IFF|International Flavors & Fragrances|소재·화학
IP|International Paper|소재·화학
INTU|인튜이트|소프트웨어·AI
ISRG|인튜이티브서지컬|헬스케어
IVZ|Invesco|금융
INVH|Invitation Homes|부동산·리츠
IQV|IQVIA|헬스케어
IRM|Iron Mountain|부동산·리츠
JBHT|J.B. Hunt|산업재·운송
JBL|Jabil|IT 하드웨어·서비스
JKHY|Jack Henry & Associates|금융
J|Jacobs Solutions|산업재·운송
JNJ|존슨앤존슨|헬스케어
JCI|존슨콘트롤즈|산업재·운송
JPM|JP모건|금융
KDP|큐리그닥터페퍼|필수소비재 (식품·생활)
KEY|KeyCorp|금융
KEYS|Keysight Technologies|IT 하드웨어·서비스
KMB|킴벌리클라크|필수소비재 (식품·생활)
KIM|Kimco Realty|부동산·리츠
KMI|킨더모건|에너지
KKR|KKR|금융
KLAC|KLA|반도체·AI
KHC|크래프트하인즈|필수소비재 (식품·생활)
KR|크로거|필수소비재 (식품·생활)
LHX|L3Harris|방산
LH|Labcorp|헬스케어
LRCX|램리서치|반도체·AI
LVS|라스베이거스샌즈|소비·모빌리티
LDOS|Leidos|산업재·운송
LEN|Lennar|소비·모빌리티
LII|Lennox International|산업재·운송
LLY|일라이릴리|헬스케어
LIN|린데|소재·화학
LYV|라이브네이션|통신·미디어
LMT|록히드마틴|방산
L|Loews Corporation|금융
LOW|로우스|소비·모빌리티
LULU|룰루레몬|소비·모빌리티
LITE|Lumentum|IT 하드웨어·서비스
LYB|LyondellBasell|소재·화학
MTB|M&T Bank|금융
MPC|마라톤페트롤리엄|에너지
MAR|메리어트|소비·모빌리티
MRSH|Marsh McLennan|금융
MLM|마틴마리에타|소재·화학
MRVL|마벨테크놀로지|반도체·AI
MAS|Masco|산업재·운송
MA|마스터카드|금융
MKC|McCormick & Company|필수소비재 (식품·생활)
MCD|맥도날드|소비·모빌리티
MCK|맥케슨|헬스케어
MDT|메드트로닉|헬스케어
MRK|머크|헬스케어
META|메타|통신·미디어
MET|메트라이프|금융
MTD|Mettler Toledo|헬스케어
MGM|MGM Resorts|소비·모빌리티
MCHP|마이크로칩|반도체·AI
MU|마이크론|반도체·AI
MSFT|마이크로소프트|소프트웨어·AI
MAA|Mid-America Apartment Communities|부동산·리츠
MRNA|모더나|헬스케어
MDLZ|몬델리즈|필수소비재 (식품·생활)
MPWR|Monolithic Power Systems|반도체·AI
MNST|몬스터베버리지|필수소비재 (식품·생활)
MCO|무디스|금융
MS|모건스탠리|금융
MOS|Mosaic Company (The)|소재·화학
MSI|Motorola Solutions|IT 하드웨어·서비스
MSCI|MSCI|금융
NDAQ|Nasdaq, Inc.|금융
NTAP|NetApp|IT 하드웨어·서비스
NFLX|넷플릭스|통신·미디어
NEM|뉴몬트|소재·화학
NWSA|News Corp (Class A)|통신·미디어
NWS|News Corp (Class B)|통신·미디어
NEE|넥스트에라에너지|전력·원전
NKE|나이키|소비·모빌리티
NI|NiSource|전력·원전
NDSN|Nordson Corporation|산업재·운송
NSC|노퍽서던|산업재·운송
NTRS|Northern Trust|금융
NOC|노스롭그루먼|방산
NCLH|Norwegian Cruise Line Holdings|소비·모빌리티
NRG|NRG에너지|전력·원전
NUE|뉴코어|소재·화학
NVDA|엔비디아|반도체·AI
NVR|NVR, Inc.|소비·모빌리티
NXPI|NXP반도체|반도체·AI
ORLY|오라일리|소비·모빌리티
OXY|옥시덴탈|에너지
OKTA|옥타|소프트웨어·AI
ODFL|Old Dominion|산업재·운송
OMC|옴니콤|통신·미디어
ON|온세미|반도체·AI
OKE|Oneok|에너지
ORCL|오라클|소프트웨어·AI
OTIS|Otis Worldwide|산업재·운송
PCAR|Paccar|산업재·운송
PKG|Packaging Corporation of America|소재·화학
PLTR|팔란티어|소프트웨어·AI
PANW|팔로알토네트웍스|사이버보안
PH|파커하니핀|산업재·운송
PAYX|Paychex|산업재·운송
PYPL|페이팔|금융
PNR|Pentair|산업재·운송
PEP|펩시코|필수소비재 (식품·생활)
PFE|화이자|헬스케어
PCG|PG&E|전력·원전
PM|필립모리스|필수소비재 (식품·생활)
PSX|필립스66|에너지
PNW|Pinnacle West Capital|전력·원전
PNC|PNC|금융
PPG|PPG Industries|소재·화학
PPL|PPL Corporation|전력·원전
PFG|Principal Financial Group|금융
PG|P&G|필수소비재 (식품·생활)
PGR|프로그레시브|금융
PLD|프롤로지스|부동산·리츠
PRU|Prudential Financial|금융
PTC|PTC Inc.|소프트웨어·AI
PEG|Public Service Enterprise Group|전력·원전
PSA|퍼블릭스토리지|부동산·리츠
PHM|PulteGroup|소비·모빌리티
Q|Qnity Electronics|반도체·AI
QCOM|퀄컴|반도체·AI
PWR|콴타서비스|산업재·운송
DGX|Quest Diagnostics|헬스케어
RL|Ralph Lauren Corporation|소비·모빌리티
RJF|Raymond James Financial|금융
RDDT|Reddit|통신·미디어
O|리얼티인컴|부동산·리츠
REG|Regency Centers|부동산·리츠
REGN|리제네론|헬스케어
RF|Regions Financial Corporation|금융
RSG|Republic Services|산업재·운송
RMD|ResMed|헬스케어
RVTY|Revvity|헬스케어
HOOD|로빈후드|금융
RKT|로켓컴퍼니즈|금융
ROK|Rockwell Automation|산업재·운송
ROL|Rollins, Inc.|산업재·운송
ROP|Roper Technologies|IT 하드웨어·서비스
ROST|로스스토어|소비·모빌리티
RCL|로열캐리비안|소비·모빌리티
RTX|RTX|방산
SPGI|S&P글로벌|금융
CRM|세일즈포스|소프트웨어·AI
SNDK|샌디스크|IT 하드웨어·서비스
SBAC|SBA Communications|부동산·리츠
SLB|Schlumberger|에너지
STX|씨게이트|IT 하드웨어·서비스
SRE|셈프라|전력·원전
NOW|서비스나우|소프트웨어·AI
SN|샤크닌자|소비·모빌리티
SHW|셔윈윌리엄스|소재·화학
SPG|사이먼프로퍼티|부동산·리츠
SKYD|Skydance|통신·미디어
SWKS|Skyworks Solutions|반도체·AI
SJM|J.M. Smucker Company (The)|필수소비재 (식품·생활)
SW|Smurfit Westrock|소재·화학
SNA|Snap-on|산업재·운송
SOLV|Solventum|헬스케어
SO|서던컴퍼니|전력·원전
LUV|사우스웨스트항공|산업재·운송
SWK|Stanley Black & Decker|산업재·운송
SBUX|스타벅스|소비·모빌리티
STT|State Street Corporation|금융
STLD|Steel Dynamics|소재·화학
STE|Steris|헬스케어
SYK|스트라이커|헬스케어
SMCI|슈퍼마이크로컴퓨터|IT 하드웨어·서비스
SYF|Synchrony Financial|금융
SNPS|시놉시스|소프트웨어·AI
SYY|Sysco|필수소비재 (식품·생활)
TMUS|T모바일|통신·미디어
TROW|T. Rowe Price|금융
TTWO|테이크투|통신·미디어
TPR|Tapestry, Inc.|소비·모빌리티
TRGP|Targa Resources|에너지
TGT|타깃|필수소비재 (식품·생활)
TEL|TE Connectivity|IT 하드웨어·서비스
TDY|Teledyne Technologies|IT 하드웨어·서비스
TER|Teradyne|반도체·AI
TSLA|테슬라|소비·모빌리티
TXN|텍사스인스트루먼트|반도체·AI
TPL|Texas Pacific Land Corporation|에너지
TXT|텍스트론|방산
TMO|써모피셔|헬스케어
TJX|TJX|소비·모빌리티
TKO|TKO Group Holdings|통신·미디어
TSCO|Tractor Supply|소비·모빌리티
TT|트레인테크놀로지스|산업재·운송
TDG|트랜스다임|방산
TRV|Travelers Companies (The)|금융
TRMB|Trimble Inc.|소프트웨어·AI
TFC|Truist Financial|금융
TWLO|트윌리오|소프트웨어·AI
TYL|Tyler Technologies|소프트웨어·AI
TSN|Tyson Foods|필수소비재 (식품·생활)
USB|US뱅코프|금융
UBER|우버|산업재·운송
UDR|UDR, Inc.|부동산·리츠
ULTA|Ulta Beauty|소비·모빌리티
UNP|유니온퍼시픽|산업재·운송
UAL|유나이티드항공|산업재·운송
UPS|UPS|산업재·운송
URI|United Rentals|산업재·운송
UNH|유나이티드헬스|헬스케어
UHS|Universal Health Services|헬스케어
VLO|발레로|에너지
VEEV|Veeva Systems|헬스케어
VTR|Ventas|부동산·리츠
VLTO|Veralto|산업재·운송
VRSN|Verisign|소프트웨어·AI
VRSK|Verisk Analytics|산업재·운송
VZ|버라이즌|통신·미디어
VRTX|버텍스|헬스케어
VRT|버티브|산업재·운송
VTRS|Viatris|헬스케어
VICI|Vici Properties|부동산·리츠
V|비자|금융
VST|비스트라|전력·원전
VMRK|Vivmark Residential|부동산·리츠
VMC|벌컨머티리얼즈|소재·화학
VYLR|Vylor|필수소비재 (식품·생활)
WRB|W. R. Berkley Corporation|금융
GWW|W. W. Grainger|산업재·운송
WAB|Wabtec|산업재·운송
WMT|월마트|필수소비재 (식품·생활)
DIS|디즈니|통신·미디어
WM|웨이스트매니지먼트|산업재·운송
WAT|Waters Corporation|헬스케어
WEC|WEC Energy Group|전력·원전
WFC|웰스파고|금융
WELL|웰타워|부동산·리츠
WST|West Pharmaceutical Services|헬스케어
WDC|웨스턴디지털|IT 하드웨어·서비스
WY|Weyerhaeuser|부동산·리츠
WSM|Williams-Sonoma, Inc.|소비·모빌리티
WMB|윌리엄스|에너지
WTW|Willis Towers Watson|금융
WDAY|워크데이|소프트웨어·AI
WYNN|Wynn Resorts|소비·모빌리티
XEL|Xcel Energy|전력·원전
XYL|Xylem Inc.|산업재·운송
YUM|얌브랜즈|소비·모빌리티
ZBRA|Zebra Technologies|IT 하드웨어·서비스
ZBH|Zimmer Biomet|헬스케어
ZTS|조에티스|헬스케어"""


def _sp500_embedded():
    rows = [ln.split("|") for ln in SP500_EMBED.strip().splitlines() if ln.count("|") == 2]
    return pd.DataFrame(rows, columns=["ticker", "name", "sector"])


@st.cache_data(ttl=7 * 24 * 3600, show_spinner=False)
def _sp500_remote():
    """성공했을 때만 캐시 (실패는 예외)"""
    from io import StringIO
    r = requests.get(SP500_URL, timeout=(6, 20))
    r.raise_for_status()
    d = pd.read_csv(StringIO(r.text))
    if len(d) < 450 or "Symbol" not in d:
        raise ValueError("S&P500 목록 이상")
    return d[["Symbol", "Security", "GICS Sector", "GICS Sub-Industry"]]


@st.cache_data(ttl=3600, show_spinner=False)
def _try_list(which):
    """목록 받기 — 실패하면 None을 1시간 기억 (화면을 누를 때마다 다시 접속하느라 느려지지 않게)"""
    try:
        return _sp500_remote() if which == "US" else _kospi200_remote()
    except Exception:
        return None


def sp500_list():
    """(DataFrame[ticker,name,sector], 출처 설명). 이름은 아는 종목만 한글(앱 내장 목록 기준)"""
    emb = _sp500_embedded()
    d = _try_list("US")
    if d is None:
        return emb, f"S&P500 {len(emb)}종목 · 앱 내장 목록 (2026-12-04 편입분까지)"
    ko, sec = dict(zip(emb["ticker"], emb["name"])), dict(zip(emb["ticker"], emb["sector"]))
    tk = d["Symbol"].astype(str).str.strip().str.replace(".", "-", regex=False)
    out = pd.DataFrame({"ticker": tk, "name": [ko.get(t, str(n).strip()) for t, n in zip(tk, d["Security"])],
                        "sector": [sec.get(t) or us_theme(g, x) for t, g, x in zip(tk, d["GICS Sector"], d["GICS Sub-Industry"])]})
    return out.drop_duplicates("ticker").reset_index(drop=True), f"S&P500 {len(out)}종목 (자동 갱신)"


@st.cache_data(ttl=7 * 24 * 3600, show_spinner=False)
def _kospi200_remote():
    """네이버 증권 코스피200 편입종목, 시가총액 큰 순 (페이지당 60종목). 150종목 미만이면 실패로 보고 캐시 안 함"""
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
    rows = {}
    for p in range(1, 11):
        r = requests.get(KOSPI200_URL.format(p=p), timeout=(6, 15), headers=hdr)
        r.raise_for_status()
        n0 = len(rows)
        for x in r.json():
            code, name = str(x.get("itemCode") or "").strip(), str(x.get("stockName") or "").strip()
            if len(code) == 6 and name:                    # 새 종목코드는 0126Z0처럼 영문자가 섞일 수 있음
                rows.setdefault(code, (code + ".KS", name, int(x.get("marketValueRaw") or 0)))
        if len(rows) == n0:
            break
    if len(rows) < 150:
        raise ValueError(f"코스피200 목록 {len(rows)}개뿐")
    d = pd.DataFrame(rows.values(), columns=["ticker", "name", "cap"])
    return d.sort_values("cap", ascending=False, kind="stable")[["ticker", "name"]].reset_index(drop=True)


def _kr_embedded():
    rows = [(x.split(" ", 1)[0] + ".KS", x.split(" ", 1)[1], ln.split("|")[0]) for ln in KR_EMBED.strip().splitlines() for x in ln.split("|")[1].split(",")]
    return pd.DataFrame(rows, columns=["ticker", "name", "sector"])


def kospi200_list():
    """(DataFrame[ticker,name,sector], 출처 설명). 순서 = 시가총액 큰 순 (내장 목록은 섹터 안에서 큰 순)"""
    base = pd.DataFrame([(t, n, sc) for sc, items in SCREEN_UNIVERSE.get("🇰🇷 국내 (KOSPI)", {}).items() for t, n in items],
                        columns=["ticker", "name", "sector"])
    emb = pd.concat([base, _kr_embedded()]).drop_duplicates("ticker").reset_index(drop=True)
    d = _try_list("KR")
    if d is None:
        return emb, f"코스피200 중심 {len(emb)}종목 · 앱 내장 목록 (2026-12-26 기준)"
    d = d.copy()
    d["sector"] = d["ticker"].map(dict(zip(emb["ticker"], emb["sector"]))).fillna("기타")
    return d, f"코스피200 {len(d)}종목 (네이버 금융 · 자동 갱신)"


SECTOR_TOP = 10        # 고르는 칸·바닥 흔적 찾기에서 섹터마다 보여 줄 최대 종목 수
# 미국: 섹터 안에서 추가 종목을 고르는 순서 (대략 시가총액이 큰 순 · 직접 정리한 목록이라 순서는 손으로 바꿔도 됨)
# 국내: kospi200_list()의 시가총액 순서를 그대로 씀
TOP_ORDER = (
    "LRCX AMAT INTC KLAC TXN QCOM ADI APP INTU CDNS SNPS ADSK GEN HONA TDG AXON HII TXT SO DUK AEP SRE D BRK-B WFC MS C AXP ABT TMO ISRG AMGN GILD PFE "
    "WMB KMI MPC PSX VLO MCD BKNG TJX LOW SBUX NKE NFLX TMUS DIS VZ T CMCSA TTWO CHTR LYV OMC FOXA CAT ETN DE UNP HON PH VRT TT JCI WM LIN NEM SHW FCX ECL APD CRH VMC MLM NUE "
    "PG KO PM PEP MO MDLZ CL MNST TGT KMB CSCO IBM APH ANET DELL GLW WDC STX SNDK ACN WELL PLD EQIX AMT SPG DLR O PSA CBRE CCI ATO AWK "
).split()
WIDE_TICKERS = (set(_sp500_embedded()["ticker"]) | set(_kr_embedded()["ticker"]) | {c + ".KS" for c in KR_REMOVED}) - CORE_TICKERS


def full_universe(market=None, top=SECTOR_TOP):
    """종목 고르는 칸 전용 목록: 기본 목록(SCREEN_UNIVERSE)의 각 섹터 뒤에 코스피200·S&P500 큰 회사를 이어 붙여 섹터당 최대 top개.
    top=None이면 전부 (이름 검색용).
    스윙 스캔은 속도 때문에 SCREEN_UNIVERSE만 씀. 반환 모양은 SCREEN_UNIVERSE와 같음 (market을 주면 그 시장만)"""
    out = {}
    for mk, groups in SCREEN_UNIVERSE.items():
        if market and mk != market:
            continue
        g = {k: list(v) for k, v in groups.items()}
        fn = {UNI_MARKET["KR"]: kospi200_list, UNI_MARKET["US"]: sp500_list}.get(mk)
        if fn:
            have, rank = {t for v in g.values() for t, _ in v}, {t: i for i, t in enumerate(TOP_ORDER)}
            more = list(fn()[0].itertuples(index=False, name=None))
            if mk == UNI_MARKET["US"]:                     # 국내 목록은 이미 시가총액 큰 순
                more.sort(key=lambda r: (rank.get(r[0], 9999), r[1]))
            for t, n, sec in more:
                if t not in have and (top is None or len(g.get(sec or "기타", [])) < top):
                    have.add(t)
                    g.setdefault(sec or "기타", []).append((t, n))
            etc = lambda k: (k.startswith("ETF"), k == "기타")  # noqa: E731
            g = dict(sorted(g.items(), key=lambda kv: etc(kv[0])))      # 기타 · ETF는 맨 뒤로
        out[mk] = g
    return out[market] if market else out


def pick_stock(label, options, key=None, fmt=str):
    """종목이 적으면 버튼, 많으면(15개 초과) 이름으로 검색되는 선택 칸"""
    if len(options) <= 15:
        return st.radio(label, options, horizontal=True, key=key, format_func=fmt)
    return st.selectbox(f"{label} {len(options)}개 — 눌러서 이름·티커로 검색", options, key=key, format_func=fmt)


VALID_MIN_BARS = 250   # 백테스트 검증 범위: 일봉 약 1년(250~260개) 이상 쌓인 종목만 시험함


def trade_scope(ticker, sector=None, n_bars=None):
    """(실전 대상 여부, 이유). 매수 판정은 바꾸지 않고 '실제 돈으로 살 대상인지'만 알려줌. n_bars = 일봉 개수(알 때만)"""
    t = str(ticker or "").upper().strip()
    if n_bars is not None and n_bars < VALID_MIN_BARS:
        return False, f"상장 1년 미만(일봉 {n_bars}개) — 백테스트 검증 범위(일봉 약 1년 이상) 밖이라 참고용"
    if not t:
        return True, ""
    if "/" in t or t.endswith(("-USD", "USDT", "-KRW")) or t.startswith("KRW-"):
        return False, "코인 신호는 참고용 (검증에서 엣지가 약함 · 비트코인 장기 적립과는 별개)"
    if "=F" in t:
        return False, "원자재 선물 신호는 참고용 (검증 표본이 적음)"
    if sector is None:
        sector = TICKER_SECTOR.get(t)
    if t in LEV_ETF or sector == "ETF·레버리지(3x)":
        return False, "레버리지 ETF 신호는 참고용 (검증에서 엣지 없음 · 변동성 손실)"
    if t in REF_ETF or (sector and str(sector).startswith("ETF")) or str(globals().get("market_choice", "")).startswith("📊"):
        return False, "ETF 신호는 참고용 (두 번의 검증 모두 엣지 없음)"
    if (t in EXPANDED and EXPANDED[t] not in EXPANDED_LIVE) or (t in WIDE_TICKERS and t not in EXPANDED):
        return False, "확장 종목 — 처음 보는 종목 검증(oos_validate) 통과 전이라 참고용"
    return True, ""


def tab_groups(market, etf=None, full=False):
    """트레이딩 룸 탭용 종목 목록: SCREEN_UNIVERSE를 그대로 읽어 {섹터: ["티커 (이름)", ...]} 형태로 변환.
    etf=True면 ETF 그룹만, False면 ETF 그룹 제외, None이면 전부. (종목은 SCREEN_UNIVERSE 한곳에서만 고치면 됨)"""
    out = {}
    for sec, items in (full_universe(market) if full else SCREEN_UNIVERSE.get(market, {})).items():
        is_etf = sec.startswith("ETF")
        if etf is True and not is_etf or etf is False and is_etf:
            continue
        out[sec.replace("ETF·", "") if etf else sec] = [f"{t} ({n})" for t, n in items]
    return out


CANDIDATE_STAGES = ["🟢 1차: 스윕 후 회복", "🟢 2차: CHoCH 확정", "🟢 3차: 리테스트", "⏳ CHoCH 안착 대기",
                    "⏳ 1차 되돌림 대기", "⏳ 3차 리테스트 대기", "🪤 회복 실패 · 재회복 대기", "🧊 손절 후 휴식", "🎯 수요 구간 도달",
                    "🧲 셋업", "🔵 매집 관찰"]          # 무릎 매수 후보 (우선순위 순)
STAGE_ORDER = CANDIDATE_STAGES + ["🎯 트리거(셋업O)", "⏳ 안착 대기", "📈 돌파(셋업X)", "🚫 추격 구간", "🟢 상승", "🟣 분배",
                                  "⛔ 200일선 하락 중", "🪤 무효화(스윕 실패)", "🪤 휩쏘", "🔴 하락", "⚠️ 데이터 오류"]
BROKE_STAGES = ("🟢 2차: CHoCH 확정", "🟢 3차: 리테스트", "⏳ CHoCH 안착 대기", "⏳ 3차 리테스트 대기",
                "🎯 트리거(셋업O)", "📈 돌파(셋업X)", "⏳ 안착 대기", "🚫 추격 구간")          # 이미 돌파선을 넘은 단계


def classify_stage(info):
    """기존 엔진의 진입 상태·국면 → 스크리너 단계. 셋업 있는 돌파(TRIGGER)와 셋업 없는 돌파(BREAKOUT)를 분리"""
    entry, phase = info.get("entry"), info.get("phase")
    if entry in ("TRIGGER", "BREAKOUT"):
        if info.get("extended"):
            return "🚫 추격 구간"
        return "🎯 트리거(셋업O)" if entry == "TRIGGER" else "📈 돌파(셋업X)"
    if entry == "SETUP":
        return "🧲 셋업"
    if entry == "PENDING":
        return "⏳ 안착 대기"
    if entry == "WHIPSAW":
        return "🪤 휩쏘"
    if entry == "BLOCKED":
        return "⛔ 200일선 하락 중"
    if entry == "DOWN":
        return "🔴 하락"
    return {"매집": "🔵 매집 관찰", "상승": "🟢 상승", "분배": "🟣 분배"}.get(phase, "🔴 하락")


def _ret_since(df, days):
    t = pd.to_datetime(df["time"])
    past = df[t <= t.iloc[-1] - pd.Timedelta(days=days)]
    if past.empty:
        return None
    return float(df["close"].iloc[-1] / past["close"].iloc[-1] - 1)


def _flow_metrics(df):
    """종목 하나의 자금 유입 지표: 거래대금 증가율(최근 20일 ÷ 그 전 120일 평균 − 1), CMF20, 50·200일선 위치"""
    c, v = df["close"].astype(float), df["volume"].astype(float) if "volume" in df.columns else None
    out = dict(거래대금증가=None, CMF=None, 오십일선거리=None, 이백일선위=None)
    if v is not None and len(df) >= 60 and v.tail(20).sum() > 0:
        dv = c * v
        prev = dv.iloc[-140:-20] if len(dv) >= 140 else dv.iloc[:-20]
        if len(prev) >= 20 and prev.mean() > 0:
            out["거래대금증가"] = float(dv.tail(20).mean() / prev.mean() - 1)
        h, l = df["high"].astype(float), df["low"].astype(float)
        mfm = ((c - l) - (h - c)) / (h - l).replace(0, np.nan)
        vv = v.tail(20)
        if vv.sum() > 0:
            out["CMF"] = float((mfm.tail(20).fillna(0) * vv).sum() / vv.sum())
    if len(c) >= 50:
        out["오십일선거리"] = float(c.iloc[-1] / c.rolling(50).mean().iloc[-1] - 1)
    if len(c) >= 200:
        out["이백일선위"] = bool(c.iloc[-1] > c.rolling(200).mean().iloc[-1])
    return out


def _verdict_label(v):
    if v["kind"] == "BUY" and v.get("grade") in GRADE_STYLE and GRADE_ACTIVE:
        t = GRADE_STYLE[v["grade"]]["title"]
    elif v.get("grade") == "C" and GRADE_ACTIVE:
        t = "⏳ C급 · 매수 보류"
    elif v.get("confirm"):
        t = "⏳ 확인 대기"
    else:
        t = VERDICT_STYLE[v["kind"]]["title"]
    return t + (f" {v['tranche']}차" if v.get("tranche") else "")


def finalize_grades(res, ov):
    """섹터 자금 흐름(상위 1/3 = 통과)을 8번째 조건으로 넣어 등급·결론을 다시 매김 (스크리너 전용)"""
    if res.empty or "_chk" not in res.columns:
        return res
    ranks = {} if ov is None or ov.empty else {(m, s_): r for m, s_, r in zip(ov["시장"], ov["섹터"], ov["흐름순위"])}
    valid = [r for r in ranks.values() if r is not None and np.isfinite(r)]
    top_cut = max(3, int(np.ceil(max(valid) / 3))) if valid else None
    res = res.copy()
    for i, r in res.iterrows():
        chk = r.get("_chk")
        if not isinstance(chk, list) or not chk:
            continue
        rk = ranks.get((r["시장"], r["섹터"]))
        flow = None if (top_cut is None or rk is None or not np.isfinite(rk)) else bool(rk <= top_cut)
        g, miss = grade_from([(k, ok, "") for k, ok in chk] + [("flow", flow, "")])
        res.at[i, "등급"], res.at[i, "빠진조건"] = g, ", ".join(miss)
        if GRADE_ACTIVE and (r.get("_kind") == "BUY" or (r.get("_kind") == "WAIT" and r.get("등급") == "C")):
            tr = r.get("_tranche")
            if not (isinstance(tr, (int, float)) and np.isfinite(tr)):
                tr = {"🟢 1차: 스윕 후 회복": 1, "🟢 2차: CHoCH 확정": 2, "🟢 3차: 리테스트": 3}.get(r["단계"])
            res.at[i, "결론"] = (GRADE_STYLE[g]["title"] + (f" {int(tr)}차" if tr else "")) if g in GRADE_STYLE else "⏳ C급 · 매수 보류"
    return res


EARN_COL_MAX = 40       # 실적 일정을 조회할 최대 종목 수 (매수·대기 후보만, 하루 캐시)


def apply_earnings(res):
    """매수·대기 후보(주식만)에 '실적' 열을 붙이고, 🟢인데 실적이 5일 안이면 '📅 실적 후 판단'으로 바꿈"""
    if res is None or res.empty or "티커" not in res.columns:
        return res
    res = res.copy()
    res["실적"] = ""
    cand = res[res["단계"].isin(CANDIDATE_STAGES) & ~res["티커"].astype(str).str.contains("/")].head(EARN_COL_MAX)
    for i, r in cand.iterrows():
        d, dt_ = earnings_days(r["티커"])
        if d is None or d < 0:
            continue
        res.at[i, "실적"] = f"D-{d}" + (" ⚠️" if d <= EARN_GUARD_DAYS else "")
        if d <= EARN_GUARD_DAYS and str(r.get("_kind")) == "BUY":
            res.at[i, "결론"] = f"📅 실적 후 판단 (D-{d})"
            res.at[i, "_kind"] = "WAIT"
            res.at[i, "_earn"] = True
    return res


def screen_row(df, market, sector, ticker, name):
    """종목 하나를 상세 화면(1일)과 같은 규칙으로 판정: 기존 엔진 + 일봉 200일선 필터 + ICT 사다리 단계 + 신호 등급"""
    row = dict(시장=market, 섹터=sector, 티커=ticker, 종목=name)
    try:
        bs = bar_status(df)
        row['기준봉'] = bs['label']
        df = closed_bars(df)                       # 상세 화면과 같은 '마감 봉' 기준
        mtf = daily_regime(df)
        info = analyze_market_cycle(df, mtf, None, False)
        ict = ict_analysis(df, info)
    except Exception as e:
        row.update(단계="⚠️ 데이터 오류", 결론="-", 비고=f"{type(e).__name__}")
        return row
    L = info["levels"]
    price = L.get("price")
    stage = ICT_STAGE_LABEL.get(ict.get("stage")) or classify_stage(info)
    plan_trig = build_trade_plan(info) if info["entry"] == "TRIGGER" else None
    verdict = ict_verdict(info, ict, plan_trig)
    lad = ict_ladder(info, ict, 1_000_000.0, 1.0, None)                # 손절선·다음 가격 계산용 (금액은 쓰지 않음)
    stop = lad["sl"] if (lad and not lad.get("err")) else None
    nxt = next((r for r in (lad or {}).get("rows", []) if r["status"] == "지금" or r["status"].startswith("대기")), None) \
        if (lad and not lad.get("err")) else None
    broke = stage in BROKE_STAGES
    ref = build_trade_plan(info, entry=price, assume_trigger=True) if price else None
    target = L["ibsl"] if (L.get("ibsl") and price and L["ibsl"] > price and not broke) else (ref["tp_struct"] if ref else None)
    tri = info.get("triple") or {}
    close = df["close"]
    tv = (close * df["volume"]).tail(20).mean() if "volume" in df.columns else None
    zn = (ict.get("zones") or [None])[0]
    rg = ict.get("range") or {}
    row.update(
        결론=_verdict_label(verdict),
        등급=verdict.get("grade") or "-", 빠진조건=", ".join(verdict.get("missing") or []),
        _chk=[(k, ok) for k, ok, _d in (verdict.get("checks") or []) if k != "flow"] or None,
        _kind=verdict["kind"], _tranche=verdict.get("tranche"),
        단계=stage, 국면=info["phase"], 국면점수=info["score"], 매집점수=info["totals"].get("매집", 0),
        진바닥3박자="".join("✓" if tri.get(k) else "✗" for k in ("crashed", "consolidating", "hl")),
        현재가=price, 돌파완료=broke,
        트리거까지=None if (broke or (nxt and nxt["status"] == "지금")) else ((nxt["price"] / price - 1) if (nxt and price) else None),
        다음차수=(f"{nxt['n']}차" + (" (지금)" if nxt["status"] == "지금" else "") if nxt else "-"),
        손절선까지=(stop / price - 1) if (stop and price) else None,
        여력위험비=((target - price) / (price - stop)) if (stop and target and price and target > price > stop) else None,
        레인지위치=rg.get("pos"), 수요구간=(f"{_fmt_price(zn['lo'])}~{_fmt_price(zn['hi'])}" if zn else "-"),
        보조필터=sum(bool(x) for x in (ict.get("filters") or {}).values()),
        이백일선=("-" if mtf.get("state") == "n/a" else
                ("위" if mtf["gap_pct"] >= 0 else "아래") + ("↗" if mtf["slope_pct"] > 0 else "↘")),
        수익률1M=_ret_since(df, 30), 수익률3M=_ret_since(df, 91), 거래대금=tv, 비고="",
        주봉=(lambda m: f"{m['icon']} {m['short']}")(W_STATE_META.get(((ict.get("wict") or {}).get("state")) or "W_NA", W_STATE_META["W_NA"])))
    row.update(_flow_metrics(df))
    if len(df) < 250:
        row['비고'] = (str(row.get('비고') or "") + f" 신규 상장(데이터 {len(df)}일 · 200일선·52주 범위 불완전)").strip()
    return row


def _yf_batch(tickers, chunk=20):
    """yfinance 묶음 조회를 chunk개씩 나눠서 실행 (메모리·요청 제한 대비). {티커: 원본 DataFrame}"""
    frames = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        try:
            big = yf.download(part, period="2y", interval="1d", group_by="ticker", auto_adjust=True, progress=False, threads=True, timeout=30)
        except Exception:
            continue
        if big is None or big.empty:
            continue
        for t in part:
            if isinstance(big.columns, pd.MultiIndex):
                if t in big.columns.get_level_values(0):
                    frames[t] = big[t].copy()
            elif len(part) == 1:
                frames[t] = big.copy()
        del big
    return frames


SCREEN_MIN_BARS = 80          # 스크리너 최소 일봉 수 (신규 상장주도 약 4개월이면 판정. 1년 미만은 '신규 상장' 표시)


@st.cache_data(ttl=3600, show_spinner=False)
def scan_market(market):
    """시장 하나 전체 스캔 (1시간 캐시). 주식은 yfinance 20종목 단위 묶음 조회, 코인은 거래소 순차 조회"""
    groups = SCREEN_UNIVERSE[market]
    rows = []
    if market == "🪙 코인":
        for sector, items in groups.items():
            for sym, name in items:
                try:
                    df, _src, err = load_crypto(sym, "1일")
                except Exception as e:
                    df, err = pd.DataFrame(), type(e).__name__
                if df is None or df.empty:
                    rows.append(dict(시장=market, 섹터=sector, 티커=sym, 종목=name, 단계="⚠️ 데이터 오류", 결론="-", 비고=str(err)[:60]))
                else:
                    rows.append(screen_row(df, market, sector, sym, name))
        return rows
    tickers = [t for items in groups.values() for t, _ in items]
    frames = _yf_batch(tickers)
    for sector, items in groups.items():
        for t, name in items:
            df, err = pd.DataFrame(), "데이터 없음"
            try:
                sub = frames.pop(t, None)                      # 처리한 원본은 바로 버려 메모리 절약
                if sub is not None:
                    sub = sub.dropna(subset=[c for c in sub.columns if str(c).lower() == "close"])
                    if len(sub) >= SCREEN_MIN_BARS:
                        df, err = _prep_yf_frame(sub, "1일")
                        df = tag_df(df, market_of(t), "1일", t)
                    else:
                        err = f"데이터 부족({len(sub)}봉)"
            except Exception as e:
                df, err = pd.DataFrame(), type(e).__name__
            if df is None or df.empty:
                rows.append(dict(시장=market, 섹터=sector, 티커=t, 종목=name, 단계="⚠️ 데이터 오류", 결론="-", 비고=str(err)[:60]))
            else:
                rows.append(screen_row(df, market, sector, t, name))
    return rows


FLOW_W = {"r3": 0.35, "r1": 0.25, "surge": 0.25, "cmf": 0.15}     # 자금 흐름 점수 가중치 (백분위 순위의 가중 평균)
FLOW_QUAD = {"주도": "🔥 주도", "약화": "🌗 주도 · 쉬어가는 중", "개선": "🌱 새로 유입", "침체": "🧊 소외"}


def _pct_rank(sr):
    sr = pd.to_numeric(sr, errors="coerce")
    return sr.rank(pct=True, method="average") * 100


def flow_score_frame(df, r3="r3", r1="r1", surge="surge", cmf="cmf"):
    """여러 그룹(섹터·테마)의 3개월·1개월 수익률, 거래대금 증가, CMF → 백분위 순위의 가중 평균 = 자금 흐름 점수(0~100)
    국면: 3개월·1개월 순위가 모두 상위 절반 = 주도, 3개월만 상위 = 약화(쉬어가는 중), 1개월만 상위 = 개선(새로 유입), 둘 다 하위 = 침체.
    순위는 상대값이라 '이 목록 안에서' 어디가 상대적으로 강한지를 뜻합니다 (절대적인 상승·하락이 아님)."""
    d = df.copy()
    rk = {k: _pct_rank(d[col]) for k, col in (("r3", r3), ("r1", r1), ("surge", surge), ("cmf", cmf))}
    num = sum(FLOW_W[k] * rk[k].fillna(50) for k in rk)
    d["흐름점수"] = num.round(0)
    q3, q1 = rk["r3"].fillna(50), rk["r1"].fillna(50)
    d["흐름국면"] = np.where(q3 >= 50, np.where(q1 >= 50, FLOW_QUAD["주도"], FLOW_QUAD["약화"]),
                         np.where(q1 >= 50, FLOW_QUAD["개선"], FLOW_QUAD["침체"]))
    d["흐름순위"] = d["흐름점수"].rank(ascending=False, method="min").astype(int)
    return d


def _is_flow_sector(sec):
    """자금 흐름 순위에 넣을 그룹: 실제 업종만 (지수·레버리지·배당채권 ETF 묶음은 업종이 아니므로 제외)"""
    return not str(sec).startswith("ETF·") or sec == "ETF·섹터테마"


def sector_overview(res):
    """섹터 한눈에 보기 + 자금 흐름 순위: 3개월·1개월 수익률(중앙값), 거래대금 증가, CMF → 흐름 점수 · 국면"""
    ok = res[res["단계"] != "⚠️ 데이터 오류"]
    if ok.empty:
        return pd.DataFrame()
    out = []
    for (mk, sec), g in ok.groupby(["시장", "섹터"], sort=False):
        cnt = g["국면"].value_counts()
        num = lambda col: pd.to_numeric(g[col], errors="coerce") if col in g.columns else pd.Series(dtype=float)
        out.append({
            "시장": mk, "섹터": sec, "종목수": len(g),
            "후보": int(g["단계"].isin(CANDIDATE_STAGES).sum()),
            "🟢매수": int(g["결론"].astype(str).str.startswith("🟢").sum()),
            "🔵매집": int(cnt.get("매집", 0)), "🟢상승": int(cnt.get("상승", 0)),
            "🟣분배": int(cnt.get("분배", 0)), "🔴하락": int(cnt.get("하락", 0)),
            "200일선 위": f"{g['이백일선'].astype(str).str.startswith('위').mean() * 100:.0f}%",
            "주봉 상승": f"{g['주봉'].astype(str).str.contains('상승|전환').mean() * 100:.0f}%" if "주봉" in g.columns else "-",
            "평균 1개월": num("수익률1M").median(), "평균 3개월": num("수익률3M").median(),
            "거래대금 증가": num("거래대금증가").median(), "CMF": num("CMF").median(),
        })
    ov = pd.DataFrame(out)
    fl = ov[ov["섹터"].map(_is_flow_sector)]
    if len(fl) >= 3:
        sc = flow_score_frame(fl, "평균 3개월", "평균 1개월", "거래대금 증가", "CMF")
        ov = ov.join(sc[["흐름점수", "흐름국면", "흐름순위"]])
    for col in ("흐름점수", "흐름국면", "흐름순위"):
        if col not in ov.columns:
            ov[col] = None
    ov["_k"] = pd.to_numeric(ov["흐름점수"], errors="coerce").fillna(-1)
    return ov.sort_values(["_k", "후보"], ascending=[False, False]).drop(columns="_k")


def _fmt_pct(v, signed=True):
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "-"
    return f"{v * 100:+.1f}%" if signed else f"{v * 100:.1f}%"


def _fmt_tv(v, market):
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "-"
    if market == "🇰🇷 국내 (KOSPI)":
        return f"₩{v / 1e8:,.0f}억"
    return f"${v / 1e6:,.0f}M"


def _fmt_px(v, market):
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "-"
    if market == "🇰🇷 국내 (KOSPI)":
        return f"₩{v:,.0f}"
    return f"${v:,.2f}" if v >= 1 else f"${v:,.4f}"


# ==========================================
# 🌊 글로벌 자금 흐름: 섹터·테마·국가·자산 ETF 비교 (모두 달러 기준이라 SPY 대비 상대강도를 바로 비교 가능)
# ==========================================
FLOW_UNIVERSE = {
    "미국 업종": [("XLK", "기술"), ("XLC", "통신·인터넷"), ("XLY", "임의소비"), ("XLP", "필수소비"), ("XLF", "금융"), ("XLV", "헬스케어"),
              ("XLI", "산업재"), ("XLE", "에너지"), ("XLB", "소재"), ("XLU", "유틸리티"), ("XLRE", "부동산")],
    "테마": [("SMH", "반도체"), ("IGV", "소프트웨어"), ("CIBR", "사이버보안"), ("BOTZ", "로봇·AI"), ("ITA", "방산·항공우주"),
           ("UFO", "우주"), ("URA", "우라늄·원자력"), ("NLR", "원자력 발전"), ("GRID", "전력망 인프라"), ("TAN", "태양광"),
           ("LIT", "2차전지·리튬"), ("XBI", "바이오"), ("KWEB", "중국 인터넷"), ("ARKK", "혁신기술")],
    "국가": [("SPY", "미국"), ("EWY", "한국"), ("EWJ", "일본"), ("EWT", "대만"), ("FXI", "중국"), ("INDA", "인도"),
           ("VGK", "유럽"), ("EEM", "신흥국")],
    "자산": [("TLT", "미국 장기채"), ("IEF", "미국 중기채"), ("GLD", "금"), ("SLV", "은"), ("USO", "원유"), ("UUP", "달러"),
           ("BTC-USD", "비트코인"), ("ETH-USD", "이더리움")],
}
FLOW_BENCH = "SPY"
# 흐름 테마 → 스크리너 섹터 (흐름이 강한 곳에서 '싸게 살' 종목을 바로 찾기 위한 연결)
FLOW_TO_SECTORS = {
    "XLK": ["빅테크", "반도체·AI", "소프트웨어·AI"], "XLC": ["빅테크", "인터넷·게임"], "XLY": ["소비·모빌리티", "자동차"],
    "XLF": ["금융"], "XLV": ["헬스케어", "바이오"], "XLI": ["전력기기", "조선", "항공우주·우주"], "XLE": ["에너지"],
    "XLU": ["전력·원전", "원전·유틸리티"], "SMH": ["반도체", "반도체·AI"], "IGV": ["소프트웨어·AI", "인터넷·게임"],
    "CIBR": ["사이버보안"], "BOTZ": ["반도체·AI", "소프트웨어·AI"], "ITA": ["방산", "방산·항공우주", "항공우주·우주"],
    "UFO": ["항공우주·우주", "방산·항공우주"], "URA": ["전력·원전", "원전·유틸리티"], "NLR": ["전력·원전", "원전·유틸리티"],
    "GRID": ["전력기기", "전력·원전"], "LIT": ["2차전지"], "XBI": ["바이오", "헬스케어"],
    "EWY": ["반도체", "자동차", "조선", "금융"], "BTC-USD": ["대장·메이저 알트"], "ETH-USD": ["대장·메이저 알트"],
}
FLOW_PULLBACK_MIN = 60      # '강한 흐름 속 눌림'으로 볼 최소 흐름 점수


@st.cache_data(ttl=3600, show_spinner=False)
def scan_flow():
    """FLOW_UNIVERSE 전체를 한 번에 조회해 그룹별 흐름 지표 계산 (1시간 캐시). 실패한 티커는 건너뜀"""
    items = [(grp, t, n) for grp, lst in FLOW_UNIVERSE.items() for t, n in lst]
    frames = _yf_batch([t for _, t, _ in items])
    data = {}
    for _grp, t, _n in items:
        sub = frames.pop(t, None)
        if sub is None:
            continue
        try:
            sub = sub.dropna(subset=[c for c in sub.columns if str(c).lower() == "close"])
            if len(sub) >= 130:
                d, _e = _prep_yf_frame(sub, "1일")
                if d is not None and not d.empty:
                    data[t] = d
        except Exception:
            continue
    bench = data.get(FLOW_BENCH)
    b1, b3 = (_ret_since(bench, 30), _ret_since(bench, 91)) if bench is not None else (None, None)
    rows = []
    for grp, t, n in items:
        d = data.get(t)
        if d is None:
            rows.append(dict(그룹=grp, 티커=t, 이름=n, 오류=True))
            continue
        r1, r3, r6 = _ret_since(d, 30), _ret_since(d, 91), _ret_since(d, 182)
        rs = lambda r, b: ((1 + r) / (1 + b) - 1) if (r is not None and b is not None) else None
        fm = _flow_metrics(d)
        rows.append(dict(그룹=grp, 티커=t, 이름=n, 오류=False, 현재가=float(d["close"].iloc[-1]),
                         r1=r1, r3=r3, r6=r6, rs1=rs(r1, b1), rs3=rs(r3, b3),
                         surge=fm["거래대금증가"], cmf=fm["CMF"], d50=fm["오십일선거리"], above200=fm["이백일선위"],
                         spark=d["close"].tail(130).tolist()))
    return rows


def flow_table(rows):
    """scan_flow 결과 → 흐름 점수·국면·눌림 여부가 붙은 표 (오류 티커 제외)"""
    df = pd.DataFrame([r for r in rows if not r.get("오류")])
    if df.empty:
        return df
    df = flow_score_frame(df, "r3", "r1", "surge", "cmf")
    df["눌림"] = (df["흐름점수"] >= FLOW_PULLBACK_MIN) & df["흐름국면"].isin([FLOW_QUAD["주도"], FLOW_QUAD["약화"]]) & \
                 (df["above200"].fillna(False).astype(bool)) & \
                 ((pd.to_numeric(df["r1"], errors="coerce") < 0) | (pd.to_numeric(df["d50"], errors="coerce").abs() <= 0.03))
    return df.sort_values("흐름점수", ascending=False)


# ==========================================
# 🔰 쉬운 보기: 전문가용 판정을 그대로 쓰고, 말과 화면만 쉽게 바꿈
# ==========================================
EASY_LIGHT = {
    "GO":   dict(icon="🟢", title="매수 조건 완료 — 아래 숫자대로 주문하세요", bg="#2e7d32"),
    "WAIT": dict(icon="⏳", title="기다리는 중 — 지금은 사지 마세요", bg="#9a7400"),
    "REST": dict(icon="🧊", title="쉬는 중 — 사지 마세요", bg="#455a64"),
    "NONE": dict(icon="⏳", title="살 자리가 아니에요 — 사지 마세요", bg="#4e5b66"),
    "STOP": dict(icon="🔴", title="사지 마세요 — 예상이 깨졌어요", bg="#c62828"),
}
EASY_STEPS = ["① 살 만한 가격대 도착", "② 바닥 신호", "③ 반등 확인", "④ 되돌림 받침"]
EASY_BIG = {
    "W_UP": ("📈", "큰 흐름(몇 달 단위)은 올라가는 중이에요. 좋은 환경이에요."),
    "W_CHOCH": ("🔄", "큰 흐름이 하락을 끝내고 돌아서는 중이에요."),
    "W_SWEEP": ("🌤", "큰 흐름은 아직 하락이지만 바닥을 다지는 신호가 있어요. 평소보다 조금 덜 사요."),
    "W_DOWN": ("📉", "큰 흐름은 아직 내려가는 중이에요. 반등이 짧게 끝날 수 있어서 평소의 절반만 사요."),
    "W_RANGE": ("➖", "큰 흐름은 옆으로 움직이는 중이에요."),
    "W_NA": ("➖", "큰 흐름을 판단할 데이터가 부족해요."),
}
EASY_GLOSSARY = [
    ("살 만한 가격대", "예전에 큰돈이 한꺼번에 사들여서 가격이 크게 오르기 시작했던 자리예요. 가격이 다시 오면 또 받쳐 줄 가능성이 높아요. (전문 용어: 주봉 수요 구간 · 오더블록 · FVG)"),
    ("바닥 신호", "가격이 최근 저점 아래로 잠깐 떨어져서 겁먹은 사람들이 팔고 나가게 만든 뒤, 같은 날(또는 2~3일 안에) 다시 그 위로 올라와 마감하는 것. 큰손이 싸게 물량을 받아 간 흔적으로 봐요. (스윕 후 회복)"),
    ("반등 확인", "반등하던 가격이 바로 위의 최근 고점(벽)을 넘어서 이틀 이상 버티는 것. '하락이 끝났다'는 확인이에요. (CHoCH)"),
    ("되돌림 받침", "벽을 넘은 가격이 다시 그 벽 높이까지 내려왔다가 받쳐지는 것. 벽이 바닥으로 바뀌었다는 확인이에요. (리테스트)"),
    ("손절 가격", "'이 아래로 내려가면 내 예상이 틀렸다'는 가격이에요. 여기서 팔아서 손실을 작게 끝내요. 손절을 미루면 작은 손실이 큰 손실이 돼요."),
    ("한 번에 사기 (v1.1)", "바닥 신호(1차) 때 정한 양을 한 번에 사고 더 사지 않아요. 검증해 보니 반등 확인(2차)·되돌림 받침(3차)에서 더 사는 건 아무 날 사는 것보다 나을 게 없었어요. 대신 오르면 손절을 평단 위로 올려 이익을 지켜요."),
]


def easy_view(df, rate, qty_dec, equity, ticker=None):
    """전문가용 판정(ICT 단계·결론·사다리)을 초보자용 신호등·문장·숫자로 바꿈"""
    bs = bar_status(df)
    dfa = closed_bars(df)
    info = analyze_market_cycle(dfa, daily_regime(dfa), None, False)
    ict = ict_analysis(dfa, info)
    curr = float(df['close'].iloc[-1])
    small = curr * rate < 1000
    F = lambda x: "-" if x is None else _won(x * rate, small)
    ticker = ticker or df.attrs.get('ticker')
    v = earnings_guard(ict_verdict(info, ict, fmt=F), ticker)
    lad = ict_ladder(info, ict, equity, rate, qty_dec)
    lad_ok = bool(lad and not lad.get('err'))
    stg = ict.get('stage', "NO_ZONE")
    s, sf, ch = ict.get('sweep'), ict.get('sweep_failing'), ict.get('choch')
    zones = ict.get('zones') or []
    nxt = next((r for r in lad['rows'] if r['status'].startswith("대기")), None) if lad_ok else None
    pct = lambda x: f"{(x / curr - 1) * 100:+.1f}%"
    step = {"NO_ZONE": 0, "IN_ZONE": 1, "SWEEP": 2, "SWEEP_EXT": 2, "RECLAIM_FAIL": 1, "PENDING": 2,
            "CHOCH": 3, "CHOCH_EXT": 3, "POST": 3, "RETEST": 4, "INVALID": 0}.get(stg, 0)
    light, why, todo = "NONE", "", ""
    if stg == "COOLDOWN":
        cd = ict['cooldown']
        step = {"SWEEP": 2, "SWEEP_EXT": 2, "PENDING": 2, "CHOCH": 3, "RETEST": 4}.get(cd['was'], 1)
        light = "REST"
        why = "최근에 이 종목에서 손절이 났어요. 과거 기록을 보면 손절 직후 바로 다시 산 경우는 대부분(85% 이상) 또 손절됐어요."
        todo = f"앞으로 약 {cd['left']}거래일은 이 종목을 사지 말고 쉬세요."
    elif stg == "INVALID":
        light = "STOP"
        why = "바닥이라고 봤던 가격이 깨졌어요. 이번 바닥 예상은 틀린 거예요."
        todo = "이 신호로 샀다면 정리하고, 새 바닥 신호가 나올 때까지 쉬세요."
    elif v.get('earn_wait'):
        light = "WAIT"
        when_ = "오늘" if v['earn_d'] == 0 else str(v['earn_d']) + "일 뒤"
        why = (f"매수 조건은 맞았지만 **{when_} 실적 발표**가 있어요. "
               "실적 날에는 하루에 크게 오르내려서 손절 가격보다 훨씬 아래에서 팔릴 수 있어요.")
        todo = "실적 발표가 끝난 뒤 종가로 신호가 그대로인지 다시 확인하고 사세요."
    elif v.get('confirm'):
        light = "WAIT"
        why = "오늘 바닥 신호가 나왔어요. 그런데 큰 흐름이 아직 하락이라 하루만 더 확인해요."
        todo = f"내일 종가가 **{F(v['confirm'])}** 위면 1차로 사세요."
    elif v['kind'] == "BUY":
        light = "GO"
        why = {"SWEEP": ("며칠 동안 옆으로 다지던 가격이 바닥 아래로 확 떨어졌다가, 거래량이 실린 큰 양봉으로 다시 올라왔어요. 대표적인 **바닥 신호**예요."
                         if "박스권" in str((s or {}).get('ctx', "")) else
                         "가격이 최근 저점 아래로 확 떨어져 겁먹은 사람들이 팔고 나간 뒤, 다시 올라와 마감했어요. 대표적인 **바닥 신호**예요."),
               "CHOCH": "반등하던 가격이 바로 위의 벽(최근 고점)을 넘고 버텼어요. **하락이 끝났다는 확인**이에요.",
               "RETEST": "벽을 넘은 가격이 다시 그 높이까지 내려왔다가 받쳐졌어요. 벽이 바닥으로 바뀐 **마지막 매수 자리**예요."}.get(stg, "매수 조건이 맞았어요.")
        todo = {1: ("**1차**에 정한 양을 한 번에 사고, 바로 손절 주문을 걸어 두세요. 더 사지 않아요." if V11_FIRST_ONLY else
                    "**1차**로 계획의 일부만 사고, 바로 손절 주문을 걸어 두세요."),
                2: "**2차**를 사세요. 1차를 못 샀다면 2차만 사요. 손절 가격은 그대로예요.",
                3: "**3차**를 사세요. 이후로는 더 사지 않아요."}.get(v.get('tranche'), "")
    elif stg == "IN_ZONE":
        light = "WAIT"
        why = "**살 만한 가격대**에 들어왔어요. 하지만 여기가 바닥인지는 아직 몰라요. 더 떨어질 수도 있어요."
        todo = (f"가격이 **{_won(nxt['price'], small)}** 아래로 잠깐 떨어졌다가 다시 그 위에서 하루를 마치면 바닥 신호예요. 그때 1차로 사요."
                if nxt else "바닥 신호(잠깐 빠졌다가 다시 올라와 마감)가 나올 때까지 기다려요.")
    elif stg == "SWEEP_EXT":
        light = "WAIT"
        why = f"바닥 신호 뒤 벌써 {(ev_up := (curr / s['rec_close'] - 1) * 100):.1f}% 올랐어요. 지금 따라 사면 비싸게 사는 거예요."
        todo = f"**{F(s['rec_close'])}** 근처까지 내려오면 1차로 사세요 (지금보다 {pct(s['rec_close'])})."
    elif stg == "RECLAIM_FAIL":
        light = "WAIT"
        why = "바닥 신호가 나왔다가, 다시 밀려서 신호가 약해졌어요."
        todo = f"종가가 **{F(sf['level'] + 0.1 * ict['atr'])}** 위로 다시 올라오면 신호가 살아나요. **{F(sf['stop'])}** 아래로 마감하면 이번 바닥은 실패예요."
    elif v.get('late_stage'):
        light = "WAIT"
        why = "바닥 신호(1차) 뒤 이미 반등이 진행 중이에요. 지금 규칙(v1.1)은 **바닥 신호 때 한 번만** 사요."
        todo = "1차로 이미 샀다면 손절 조건주문을 유지하고, 안 샀다면 새로 사지 말고 다음 바닥 신호를 기다려요."
    elif stg == "PENDING":
        light = "WAIT"
        why = f"반등이 위쪽 벽({F(ch['level'])})을 막 넘었어요. 진짜 넘은 건지 이틀 지켜보는 중이에요."
        todo = "이틀 동안 그 위에서 마감하면 2차로 사요. 미리 사지 마세요."
    elif stg in ("CHOCH_EXT", "POST"):
        light = "WAIT"
        why = "하락이 끝난 건 확인됐지만 이미 많이 올랐어요. 지금 사면 쫓아가는 매수예요."
        todo = f"**{F(ch['level'])}** 근처까지 되돌아와서 받쳐지면 3차로 사요 (지금보다 {pct(ch['level'])})."
    else:
        z = zones[0] if zones else None
        light = "NONE"
        if v['kind'] == "NO":
            light = "STOP"
            why = "가격이 아직 내려가는 중이에요. 떨어지는 칼을 잡지 마세요."
        else:
            why = "지금 가격은 **살 만한 가격대**보다 위에 있어요. 여기서 사면 바닥이 아니라 중간에서 사는 셈이에요."
        todo = (f"**{F(z['hi'])}** 근처(지금보다 {pct(z['hi'])})까지 내려오면 다시 확인하세요." if z else
                "아래에 살 만한 가격대가 보이지 않아요. 다른 종목을 보거나 기다리세요.")
        ib = (info.get('levels') or {}).get('ibsl')
        if ib and ib > curr:
            todo += f" 또는 종가가 **{F(ib)}** 위로 올라서면 하락이 멈췄다는 신호예요."
    wi = ict.get('wict') or {}
    big_icon, big_txt = EASY_BIG.get(wi.get('state', "W_NA"), EASY_BIG["W_NA"])
    if wi.get('state') in ("W_DOWN", "W_SWEEP") and wi.get('level'):
        big_txt += f" 큰 흐름이 바뀌는 기준은 **{F(wi['level'])}** 이에요 (지금보다 {pct(wi['level'])})."
    try:
        vol_big, vol_txt, _ap = vol_profile(dfa, ticker if (ticker and "/" not in str(ticker)) else None)
    except Exception:
        vol_big, vol_txt = False, ""
    earn_d, earn_dt = earnings_days(ticker) if (ticker and "/" not in str(ticker)) else (None, None)
    return dict(scope=trade_scope(ticker, n_bars=len(df)), light=light, why=why, todo=todo, step=step, stage=stg, v=v, lad=lad, lad_ok=lad_ok, nxt=nxt, ict=ict,
                vol_big=vol_big, vol_txt=vol_txt, earn_d=earn_d, earn_dt=earn_dt,
                info=info, bs=bs, curr=curr, small=small, big=(big_icon, big_txt), df=df, zones=zones)


def _easy_chart(df, rate, lines, zones):
    d = df.tail(120)
    fig = go.Figure(data=[go.Candlestick(x=d['time'], open=d['open'] * rate, high=d['high'] * rate, low=d['low'] * rate,
                                         close=d['close'] * rate, increasing_line_color="#ef5350", decreasing_line_color="#1e88e5",
                                         name="가격")])
    for z in (zones or [])[:2]:
        fig.add_hrect(y0=z['lo'] * rate, y1=z['hi'] * rate, fillcolor="#26a69a", opacity=0.13, line_width=0,
                      annotation_text="살 만한 가격대", annotation_position="top left")
    for y, label, color in lines:
        if y is not None and np.isfinite(y):
            fig.add_hline(y=y, line_dash="dash", line_color=color, line_width=2, annotation_text=label, annotation_position="right")
    fig.update_layout(height=420, margin=dict(l=0, r=0, t=10, b=0), xaxis_rangeslider_visible=False, showlegend=False)
    return fig


def render_easy(ev, name, rate, qty_dec, long_mode, premium=None):
    L = EASY_LIGHT[ev['light']]
    small = ev['small']
    st.markdown(
        f"""<div style="background:{L['bg']};color:#fff;padding:18px 20px;border-radius:14px;margin:6px 0 12px 0">
<div style="font-size:15px;opacity:.9">{name} · 지금 가격 {_won(ev['curr'] * rate, small)}</div>
<div style="font-size:32px;font-weight:800;line-height:1.3;margin-top:4px">{L['icon']} {L['title']}</div>
<div style="font-size:16px;margin-top:8px;line-height:1.55">{ev['why'].replace('**', '')}</div></div>""", unsafe_allow_html=True)
    st.markdown(f"#### 👉 할 일: {ev['todo']}")
    sc_ok, sc_why = ev.get('scope') or (True, "")
    if not sc_ok and not long_mode:
        st.info(f"ℹ️ 이 종목은 참고·연습용이에요 — {sc_why}. 실제 돈으로는 국내·미국 개별 주식만 사요.")
    try:
        d_ = ev['df']
        chg = float(d_['close'].iloc[-1] / d_['close'].iloc[-2] - 1) * 100 if len(d_) > 1 else 0.0
        if ev['light'] != "GO" and chg >= 3:
            st.warning(f"오늘 {chg:+.1f}% 올랐다고 따라 사지 마세요. 조건이 맞을 때(🟢)만 삽니다. 놓친 기회보다 쫓아가서 물리는 손실이 더 커요.")
    except Exception:
        pass
    if ev.get('earn_d') is not None and ev['earn_d'] >= 0 and not ev['v'].get('earn_wait'):
        st.info(f"📅 실적 발표: {ev['earn_dt']:%m/%d} (D-{ev['earn_d']})"
                + (" — 발표 전 5일 안에는 새로 사지 않아요." if ev['earn_d'] <= 14 else ""))
    if ev.get('vol_big'):
        st.warning(f"🎢 출렁임이 큰 종목이에요 ({ev['vol_txt']}). 손절 가격이 멀어지는 만큼 살 양이 적게 나와요. 처음엔 작게 사세요.")
    if ev['bs'].get('label'):
        st.caption(f"🕒 판단 기준: {ev['bs']['label']}" + (" · ⚠️ 오늘 데이터가 아직 안 들어왔어요. 잠시 뒤 새로고침하세요." if ev['bs'].get('stale') else ""))

    # 진행 단계 (4칸)
    chips = []
    for i, nm in enumerate(EASY_STEPS, start=1):
        done = i <= ev['step']
        cur = i == ev['step'] + 1 and ev['light'] not in ("STOP",)
        bg = "#2e7d32" if done else ("#1f2937" if not cur else "#374151")
        bd = "2px solid #fbbf24" if cur else "1px solid #374151"
        chips.append(f'<div style="flex:1;min-width:120px;background:{bg};border:{bd};color:#fff;border-radius:10px;padding:8px 10px;font-size:14px;text-align:center">'
                     f'{"✅ " if done else ("👀 " if cur else "")}{nm}</div>')
    st.markdown(f'<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0 4px 0">{"".join(chips)}</div>', unsafe_allow_html=True)
    st.caption("✅ 지나온 단계 · 👀 지금 기다리는 단계. 보통 ①→②→③→④ 순서로 진행되고, "
               + ("**② 바닥 신호 때 한 번에** 사요 (③·④에서 더 사지 않아요)." if V11_FIRST_ONLY else "②·③·④에서 나눠 사요."))

    lad, nxt = ev['lad'], ev['nxt']
    lines = []
    if not long_mode:
        c1, c2, c3 = st.columns(3)
        if ev['light'] == "GO" and ev['lad_ok'] and lad.get('now'):
            r = lad['now']
            cap_ = lad.get('cap_px') or r['price']
            c1.metric("💰 내일 시가에 사기 · 최고", _wu(cap_, rate, small), f"{r['n']}차 · 오늘 종가 +{OPEN_CAP_PCT:g}%까지", delta_color="off")
            c2.metric("🛑 손절 가격", _wu(lad['sl'], rate, small), f"이 아래로 마감하면 팔기 ({lad['sl_pct']:+.1f}%)", delta_color="off")
            c3.metric("📦 이번에 살 양", _qty_txt(r['qty'], qty_dec), f"약 {_won(r['amount'])}", delta_color="off")
            us_ = bool(rate) and abs(float(rate) - 1.0) > 1e-9
            st.caption(("미국 정규장 시작 때" if us_ else "장 시작 전 동시호가(08:30~09:00)에") + f" '최고' 가격으로 지정가를 걸어요. "
                       "시가가 그보다 낮으면 시가에 사지고, 더 높게 시작하면 이번엔 건너뛰어요. "
                       "오늘 종가에 걸어 두고 기다리면 좋은 신호를 놓치기 쉬워요(검증 결과).")
            lines = [(r['price'], "신호 가격", "#42a5f5"), (lad['sl'], "손절", "#ef5350")]
            if r['qty'] == 0:
                o_ = lad.get('over1')
                st.warning((f"1주만 사도 손절되면 {_won(o_['loss'])} (총자산의 {o_['pct']:.1f}%)를 잃어서 정한 한도를 넘어요. " if o_ else
                            "이번 차수는 살 양이 0이에요. ")
                           + "**이번엔 넘어가세요.** 한도를 넘겨 1주씩 사면 손절 몇 번에 계좌가 크게 줄어요.")
        elif ev['lad_ok'] and nxt and ev['light'] in ("WAIT", "NONE"):
            c1.metric("⏰ 기다릴 가격", _won(nxt['price'], small), nxt.get('cond'), delta_color="off")
            c2.metric("🛑 그때 손절 가격", _wu(lad['sl'], rate, small), f"{lad['sl_pct']:+.1f}%", delta_color="off")
            c3.metric("📦 그때 살 양", _qty_txt(nxt['qty'], qty_dec), "지금은 0", delta_color="off")
            lines = [(nxt['price'], "기다릴 가격", "#fbbf24"), (lad['sl'], "손절", "#ef5350")]
        else:
            c1.metric("📦 지금 살 양", "0")
            z = (ev['zones'] or [None])[0]
            c2.metric("⏰ 다시 볼 가격", _won(z['hi'] * rate, small) if z else "-", f"지금보다 {(z['hi'] / ev['curr'] - 1) * 100:+.1f}%" if z else None, delta_color="off")
            c3.metric("📍 지금 가격", _won(ev['curr'] * rate, small))
            if z:
                lines = [(z['hi'] * rate, "다시 볼 가격", "#fbbf24")]
        if lad.get('shares'):
            pl_ = lad.get('plan_loss_pct', float('nan'))
            st.caption(f"차수마다 정한 주식 수({'·'.join(str(x) for x in SHARES_PER_TRANCHE)}주)로 사요. 1·2·3차를 다 사고 손절되면 "
                       f"{_won(lad.get('plan_loss', 0))}" + (f" (총자산의 {pl_:.1f}%)" if np.isfinite(pl_) else "") + "를 잃어요. 수량은 왼쪽 사이드바에서 바꿀 수 있어요.")
            if np.isfinite(pl_) and pl_ > 10:
                st.warning(f"다 사고 손절되면 총자산의 {pl_:.0f}%를 잃는 계획이에요. 1차만 사거나 이번엔 넘어가는 것도 생각해 보세요.")
        elif lad.get('v11') or SIZE_MODE == "v11":
            st.caption(f"살 양은 '손절 가격까지 떨어져도 총자산의 {RISK_PER_TRADE:g}%(₩{EQUITY * RISK_PER_TRADE / 100:,.0f})만 잃도록' 계산했어요. "
                       "바닥 신호 때 한 번에 사고 더 사지 않아요. 남은 현금보다 많으면 살 수 있는 만큼만 사요.")
        else:
            st.caption(f"살 양은 '손절 가격까지 떨어져도 총자산의 {RISK_PER_TRADE:g}% 이내만 잃도록' 계산했어요. 1·2·3차로 나눠 사서 한 번에 다 사지 않아요. "
                       "총자산과 %는 왼쪽 사이드바에서 바꿀 수 있어요.")
    else:
        plan = long_term_plan(ev['ict'], ev['v'])
        if plan:
            p_adj = (1 + premium['prem']) if (premium and premium.get('prem') is not None) else 1.0
            b1, b2 = st.columns(2)
            with b1:
                bud = st.number_input("추가로 모아갈 돈 (원)", min_value=0.0, value=0.0, step=100_000.0, format="%.0f", key="easy_bud")
            with b2:
                wk = st.number_input("매주 적립액 (원)", min_value=0.0, value=100_000.0, step=10_000.0, format="%.0f", key="easy_wk")
            bud = bud if isinstance(bud, (int, float)) else 0.0
            wk = wk if isinstance(wk, (int, float)) else 0.0
            cols = st.columns(len(plan['steps']))
            for k, (col, (pr, why), w) in enumerate(zip(cols, plan['steps'], LT_SPLIT), start=1):
                krw = pr * rate * p_adj
                amt = bud * w
                col.metric(f"{k}차 모아갈 가격", _won(krw, small), (f"{_won(amt)} · " if amt else "") + why.replace(" (지정가)", ""), delta_color="off")
                lines.append((krw / p_adj, f"{k}차", "#42a5f5"))
            st.markdown(f"- **매주 {_won(wk)}** 은 가격과 상관없이 계속 사요. 떨어질 때 멈추지 않는 게 제일 중요해요.")
            st.markdown(f"- 2·3차는 그 가격에 **미리 지정가 주문**을 걸어 둬도 돼요 (장기 적립은 손절이 없어요).")
            st.markdown(f"- 🔁 **다시 생각할 가격**: 주간 종가가 **{_won(plan['review'] * rate * p_adj, small)}** 아래면 추가 매수를 멈추고 계획을 다시 봐요. 자동으로 파는 가격이 아니에요.")
            lines.append((plan['review'] * rate, "다시 생각할 가격", "#ef5350"))
            if p_adj != 1.0:
                st.caption(f"가격은 업비트 기준이에요 (해외 시세 × 환율에 김프 {premium['prem'] * 100:+.2f}% 반영).")
        else:
            st.info("모아갈 가격을 계산할 데이터가 부족해요. 매주 같은 금액으로 적립만 하세요.")

    st.markdown(f"**{ev['big'][0]} 큰 흐름**: {ev['big'][1]}")
    try:
        st.plotly_chart(_easy_chart(ev['df'], rate, lines, ev['zones']), width="stretch")
        st.caption("빨간 봉 = 오른 날, 파란 봉 = 내린 날 · 초록 띠 = 살 만한 가격대 · 점선 = 위 숫자들")
    except Exception:
        pass

    with st.expander("✅ 꼭 지킬 약속 3가지", expanded=ev['light'] == "GO"):
        st.markdown("1. **🟢일 때만 사요.** ⏳는 '조건을 기다리는 중'이라는 뜻이지 사라는 뜻이 아니에요.\n"
                    "2. **사자마자 손절 주문을 걸어요.** 손절 가격 아래로 마감하면 미련 없이 팔아요. (장기 적립은 예외)\n"
                    "3. **손절 뒤에 다시 산다면 새 신호가 나왔을 때만, 같은 크기로 사요.** 잃은 돈을 되찾으려고 크게 사면 안 돼요.\n\n"
                    "보너스: 열 번 중 예닐곱 번은 작게 잃는 게 정상이에요. 오르면 규칙대로 손절을 평단으로, 그 뒤 추세선으로 올려 이익을 지켜요.")
    with st.expander("📖 용어가 궁금하면"):
        for term, desc in EASY_GLOSSARY:
            st.markdown(f"- **{term}**: {desc}")
    st.caption("※ 규칙에 따라 계산한 참고 정보이며 수익을 보장하지 않아요. 투자 판단과 책임은 본인에게 있어요.")


EASY_STAGE_TXT = {"🟢 1차: 스윕 후 회복": "바닥 신호 (1차)", "🟢 2차: CHoCH 확정": "반등 확인 (2차)", "🟢 3차: 리테스트": "되돌림 받침 (3차)"}


def easy_go_rows():
    """세션에 저장된 스캔 결과(쉬운 보기 · 스크리너)에서 🟢 매수 조건 완료 종목만 모음 (시장 중복 제거)"""
    frames = []
    for mk in SCREEN_UNIVERSE:
        rows = st.session_state.get(f"easy_rows_{mk}")
        if rows:
            frames.append(pd.DataFrame(rows))
    sr = st.session_state.get("scan_rows")
    if sr:
        frames.append(pd.DataFrame(sr))
    if not frames:
        return None, set()
    allr = pd.concat(frames, ignore_index=True)
    scanned = set(allr["시장"].dropna().unique()) if "시장" in allr.columns else set()
    if "_kind" not in allr.columns:
        return allr.iloc[0:0], scanned
    allr = allr.drop_duplicates(subset=["티커"], keep="last")
    go_ = allr[allr["_kind"].astype(str) == "BUY"].copy()
    go_["_ord"] = go_["단계"].map({x: i for i, x in enumerate(STAGE_ORDER)}).fillna(99)
    go_["_ref"] = [0 if (trade_scope(t, s)[0] and "신규 상장" not in str(b)) else 1
                   for t, s, b in zip(go_["티커"], go_.get("섹터", pd.Series(None, index=go_.index)), go_.get("비고", pd.Series("", index=go_.index)))]
    return go_.sort_values(["_ref", "_ord", "시장"]), scanned


def render_easy_top():
    """쉬운 보기 맨 위: 오늘 🟢 매수 조건 완료 종목 카드 (누르면 아래 상세 화면이 그 종목으로 바뀜)"""
    st.subheader("🟢 오늘 매수 조건이 완료된 종목")
    b1, b2 = st.columns([1, 2])
    with b1:
        go_scan = st.button("🔄 전체 시장 훑기", key="easy_scan_all", help="국내·미국·코인을 모두 훑어요. 처음엔 2~4분, 이후 1시간은 저장된 결과를 써요.")
    if go_scan:
        for mk in SCREEN_UNIVERSE:
            try:
                with st.spinner(f"{mk} 훑는 중..."):
                    rows = scan_market(mk)
                try:
                    rows = apply_earnings(pd.DataFrame(rows)).to_dict("records")
                except Exception:
                    pass
                st.session_state[f"easy_rows_{mk}"] = rows
            except Exception as e:
                st.warning(f"{mk}를 불러오지 못했어요 ({type(e).__name__}).")
        st.session_state["easy_scan_time"] = pd.Timestamp.now(tz="Asia/Seoul").strftime("%m/%d %H:%M")
    go_, scanned = easy_go_rows()
    with b2:
        if scanned:
            st.caption(f"훑은 시장: {', '.join(sorted(scanned))}" + (f" · {st.session_state.get('easy_scan_time')}" if st.session_state.get('easy_scan_time') else "")
                       + " · 1시간마다 새로 계산")
    if go_ is None:
        st.info("아직 훑은 결과가 없어요. **🔄 전체 시장 훑기**를 누르면 오늘 살 만한 종목만 골라서 보여 드려요.")
        return
    if go_.empty:
        st.success("오늘은 매수 조건이 완료된 종목이 없어요. 이런 날은 **아무것도 안 사는 게 정답**이에요.")
        return
    cols = st.columns(2)
    for k, (_, r) in enumerate(go_.head(12).iterrows()):
        mk = r.get("시장", "")
        with cols[k % 2]:
            with st.container(border=True):
                ref_ = int(r.get('_ref', 0) or 0) == 1
                st.markdown(f"**{r['종목']}** · {mk.split(' ')[0]} {r.get('섹터', '')}" + (" · 🏷️ 참고용" if ref_ else ""))
                st.caption(f"{EASY_STAGE_TXT.get(r['단계'], r['단계'])} · 지금 {_fmt_px(r['현재가'], mk)} · 손절까지 {_fmt_pct(r.get('손절선까지'))}"
                           + (f" · 실적 {r['실적']}" if str(r.get('실적') or "") else ""))
                if st.button("자세히 보기", key=f"easy_go_{r['티커']}"):
                    st.session_state["easy_mk"] = mk
                    st.session_state["easy_pick"] = f"{r['종목']} ({r['티커']})"
    if len(go_) > 12:
        st.caption(f"외 {len(go_) - 12}개 — 🔎 스크리너 탭에서 전체를 볼 수 있어요.")
    st.caption("같은 업종 종목은 같이 움직여요. 여러 개가 떠도 업종마다 하나씩, 동시에 2~3종목까지만 사세요. "
               "🏷️ 참고용(ETF·레버리지·코인·원자재·상장 1년 미만)은 검증에서 엣지가 없거나 검증 범위 밖이라 실제 돈으로는 사지 않아요.")


def render_easy_board(res, market):
    """스크리너 결과를 신호등 세 줄로: 🟢 지금 사도 되는 자리 / 🟡 곧 기회 / 🧊 쉬는 중"""
    if res.empty or "단계" not in res.columns:
        st.info("결과가 없어요.")
        return
    kind = res["_kind"].astype(str) if "_kind" in res.columns else pd.Series("", index=res.index)
    stage = res["단계"].astype(str)
    wait_st = ("🎯 수요 구간 도달", "⏳ CHoCH 안착 대기", "⏳ 1차 되돌림 대기", "⏳ 3차 리테스트 대기", "🪤 회복 실패 · 재회복 대기")
    go_ = res[kind == "BUY"]
    wait = res[(kind != "BUY") & stage.isin(wait_st)]
    rest = res[stage == "🧊 손절 후 휴식"]
    easy_stage = {"🟢 1차: 스윕 후 회복": "바닥 신호 (1차)", "🟢 2차: CHoCH 확정": "반등 확인 (2차)", "🟢 3차: 리테스트": "되돌림 받침 (3차)",
                  "🎯 수요 구간 도달": "살 만한 가격대 도착 · 바닥 신호 대기", "⏳ CHoCH 안착 대기": "반등 확인 중 (이틀 지켜보기)",
                  "⏳ 1차 되돌림 대기": "바닥 신호 후 너무 올라 되돌림 대기", "⏳ 3차 리테스트 대기": "반등 확인 후 되돌림 대기",
                  "🪤 회복 실패 · 재회복 대기": "바닥 신호가 약해져 재회복 대기"}
    def _px(v):
        return _fmt_px(v, market)
    st.markdown(f"**🟢 지금 사도 되는 자리 ({len(go_)}개)**")
    if go_.empty:
        st.caption("없어요. 이런 날은 아무것도 안 사는 게 정답이에요.")
    else:
        st.dataframe(pd.DataFrame({"종목": go_["종목"], "상태": go_["단계"].map(easy_stage).fillna(go_["단계"]), "지금 가격": go_["현재가"].map(_px),
                                   "손절까지": go_["손절선까지"].map(_fmt_pct)}), hide_index=True, width="stretch")
    st.markdown(f"**⏳ 조건을 기다리는 중 — 아직 사지 마세요 ({len(wait)}개)**")
    if wait.empty:
        st.caption("없어요.")
    else:
        st.dataframe(pd.DataFrame({"종목": wait["종목"], "상태": wait["단계"].map(easy_stage).fillna(wait["단계"]),
                                   "지금 가격": wait["현재가"].map(_px),
                                   "기다릴 가격까지": [("지금" if "(지금)" in str(nx) else _fmt_pct(t)) for t, nx in zip(wait["트리거까지"], wait["다음차수"])]}),
                     hide_index=True, width="stretch")
    if not rest.empty:
        st.caption("🧊 쉬는 중(최근 손절): " + ", ".join(rest["종목"].astype(str)))
    st.caption("자세히 보고 싶은 종목은 위의 '종목'에서 고르면 신호등과 숫자를 보여 드려요.")


# ==========================================
# 🟢 오늘의 매수 (텔레그램 알림과 같은 기준 + v1.1 수량 · 보유·섹터·현금 반영)
# ==========================================
def _universe_index():
    """티커 → (섹터, 종목명, 시장)"""
    out = {}
    for mk, secs in SCREEN_UNIVERSE.items():
        for sec, items in secs.items():
            for t, n in items:
                out[t] = (sec, n, mk)
    return out


def _go_detail(mk, label):
    st.session_state["nav"] = "🔍 종목 상세"
    st.session_state["easy_mk"] = mk
    st.session_state["easy_pick"] = label


def _scan_all_markets():
    for mk in SCREEN_UNIVERSE:
        try:
            n_mk = sum(len(v) for v in SCREEN_UNIVERSE[mk].values())
            with st.spinner(f"{mk} {n_mk}종목 훑는 중... (처음 한 번은 몇 분 걸려요)"):
                rows = scan_market(mk)
            try:
                rows = apply_earnings(pd.DataFrame(rows)).to_dict("records")
            except Exception:
                pass
            st.session_state[f"easy_rows_{mk}"] = rows
        except Exception as e:
            st.warning(f"{mk}를 불러오지 못했어요 ({type(e).__name__}).")
    st.session_state["easy_scan_time"] = pd.Timestamp.now(tz="Asia/Seoul").strftime("%m/%d %H:%M")


def render_today():
    _title("🟢 오늘의 매수")
    st.caption("텔레그램 알림과 같은 기준이에요 — 전 시장에서 **1차 매수가 유효한 실전 대상 개별주**만 보여 줘요.")
    if EXPANDED:
        n_kr = sum(1 for v in EXPANDED.values() if v == "KR")
        st.caption(f"📚 확장 종목 {len(EXPANDED)}개(국내 {n_kr} · 미국 {len(EXPANDED) - n_kr})도 함께 훑어요 — "
                   + ("실전 대상: " + " · ".join({"KR": "국내", "US": "미국"}[m] for m in sorted(EXPANDED_LIVE)) if EXPANDED_LIVE
                      else "아직 처음 보는 종목 검증 전이라 확장 종목 신호는 아래 '참고' 칸에만 보여요."))
    uidx = _universe_index()
    opts = {f"{n} ({t})": t for t, (sec, n, mk) in uidx.items()}
    try:
        hold0 = [x for x in str(st.query_params.get("hold", "")).split(",") if x]
    except Exception:
        hold0 = []
    held = st.multiselect("보유 중인 종목 (자리·섹터 계산용)", list(opts), default=[k for k, t in opts.items() if t in hold0], key="today_hold")
    held = held if isinstance(held, list) else []
    held_t = [opts[k] for k in held if k in opts]
    held_sec = {uidx[t][0] for t in held_t}
    slots = max(0, 3 - len(held_t))
    try:
        hv = ",".join(held_t)
        if st.query_params.get("hold", "") != hv:
            st.query_params["hold"] = hv
    except Exception:
        pass
    b1, b2 = st.columns([1, 2])
    with b1:
        if st.button("🔄 전체 시장 훑기", key="today_scan", type="primary", help="국내·미국을 모두 훑어요. 처음엔 2~4분, 이후 1시간은 저장된 결과를 써요."):
            _scan_all_markets()
    frames = [pd.DataFrame(st.session_state[f"easy_rows_{mk}"]) for mk in SCREEN_UNIVERSE if st.session_state.get(f"easy_rows_{mk}")]
    with b2:
        st.caption(f"보유 {len(held_t)}종목 · 남은 자리 **{slots}개**"
                   + (f" · 마지막으로 훑은 시각 {st.session_state.get('easy_scan_time')}" if st.session_state.get('easy_scan_time') else ""))
    if not frames:
        st.info("아직 훑은 결과가 없어요. **🔄 전체 시장 훑기**를 누르면 오늘 1차 매수 후보만 골라 드려요.")
        return
    allr = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["티커"], keep="last")
    for col in ("_kind", "_tranche", "섹터", "비고", "손절선까지", "현재가", "실적"):
        if col not in allr.columns:
            allr[col] = None
    go_ = allr[(allr["_kind"].astype(str) == "BUY") & (pd.to_numeric(allr["_tranche"], errors="coerce") == 1)]
    go_ = go_[[trade_scope(t, s)[0] and "신규 상장" not in str(b) for t, s, b in zip(go_["티커"], go_["섹터"], go_["비고"])]]
    if go_.empty:
        st.success("오늘은 1차 매수 타점이 없어요. 이런 날은 **아무것도 안 사는 게 정답**이에요.")
        return
    out = []
    for _, r in go_.iterrows():
        t, px, sd = r["티커"], r["현재가"], r["손절선까지"]
        if px is None or sd is None or not np.isfinite(px) or not np.isfinite(sd):
            continue
        kr = str(t).endswith((".KS", ".KQ"))
        rate = 1.0 if kr else KRW_RATE
        qd = 0 if kr else US_QTY_DEC
        stop = px * (1 + sd)
        cap = px * (1 + OPEN_CAP_PCT / 100)
        sec = r["섹터"] or uidx.get(t, ("기타",))[0]
        state = "✅ 매수 가능"
        if t in held_t:
            state = "⛔ 보유 중"
        elif sec in held_sec:
            state = f"⛔ 같은 섹터 보유"
        elif slots == 0:
            state = "⛔ 자리 없음 (3종목 보유)"
        fx = (lambda v: f"₩{v:,.0f}") if kr else (lambda v: f"${v:,.2f}")
        out.append({"상태": state, "종목": r["종목"], "섹터": sec, "시장": "국내" if kr else "미국",
                    "신호 종가": fx(px), "주문 상한 (+3%)": fx(cap), "손절가": fx(stop), "손절폭": f"{sd * 100:+.1f}%",
                    "실적": str(r.get("실적") or ""), "_ok": state.startswith("✅"), "_sd": sd, "_t": t, "_mk": uidx.get(t, (None, None, r.get("시장")))[2] or r.get("시장")})
    if not out:
        st.success("오늘은 1차 매수 타점이 없어요.")
        return
    tab = pd.DataFrame(out).sort_values(["_ok", "_sd"], ascending=[False, False])
    n_ok = int(tab["_ok"].sum())
    if n_ok:
        st.success(f"지금 살 수 있는 후보 **{n_ok}개** — 남은 자리 {slots}개 안에서, 섹터가 겹치지 않게 고르세요.")
    else:
        st.warning("1차 신호는 있지만 지금 규칙(보유·섹터·자리)으로 살 수 있는 종목은 없어요.")
    show = tab.drop(columns=[c for c in tab.columns if c.startswith("_")])
    st.dataframe(show, hide_index=True, width="stretch")
    st.caption("주문: 신호 다음 날 시가 · 국내는 동시호가(08:30~09:00), 미국은 정규장 시작용 지정가로 '주문 상한'을 걸어요. "
               "그보다 높게 시작하면 건너뛰어요. 체결 즉시 '손절가'에 장중 스탑 주문 → 이후 매도 규칙(추세 추종 A)대로 손절선을 올려 관리해요.")
    st.caption("여러 개 중 고르는 기준은 규칙에 없어요 (검증상 국내 종목의 1차 우위가 미국보다 뚜렷했어요).")
    ok_rows = tab[tab["_ok"]]
    if not ok_rows.empty:
        st.markdown("**🔍 자세히 보기**")
        cols = st.columns(min(4, len(ok_rows)))
        for k, (_, r) in enumerate(ok_rows.iterrows()):
            nm = uidx.get(r["_t"], (None, r["종목"], None))[1]
            cols[k % len(cols)].button(f"{r['종목']}", key=f"today_go_{r['_t']}", on_click=_go_detail,
                                       args=(r["_mk"], f"{nm} ({r['_t']})"), width="stretch")
    with st.expander("ℹ️ 1차 신호가 났지만 빠진 종목 (확장 종목 검증 전 · ETF·코인·원자재·상장 1년 미만 · 실적 발표 5일 이내)"):
        ref = allr[(allr["_kind"].astype(str) == "BUY") & (pd.to_numeric(allr["_tranche"], errors="coerce") == 1)]
        ref = ref[[not (trade_scope(t, s)[0] and "신규 상장" not in str(b)) for t, s, b in zip(ref["티커"], ref["섹터"], ref["비고"])]]
        exp_ref = ref[[str(t).upper() in EXPANDED and "신규 상장" not in str(b) for t, b in zip(ref["티커"], ref["비고"])]]
        if not exp_ref.empty:
            st.caption("📚 확장 종목(검증 전 · 참고): " + ", ".join(f"{n}({sec})" for n, sec in zip(exp_ref["종목"].astype(str), exp_ref["섹터"].astype(str))))
            ref = ref.drop(exp_ref.index)
        earn = allr[allr.get("단계", pd.Series("", index=allr.index)).astype(str).str.contains("실적", na=False)]
        if ref.empty and earn.empty:
            st.caption("없어요.")
        else:
            if not ref.empty:
                st.caption("참고용(실제 돈으로는 안 삼): " + ", ".join(ref["종목"].astype(str)))
            if not earn.empty:
                st.caption("실적 발표 후 판단: " + ", ".join(earn["종목"].astype(str)))


# ==========================================
# 사이드바 네비게이션
# ==========================================
st.sidebar.title("🧭 PRO 퀀트 네비게이션")
NAV = ["🏠 홈", "🟢 스윙 매매", "🌱 장기 투자 (위성)", "🌍 시장·금리", "📚 참고 시장 (전문가)"]
# 비슷한 화면은 묶고(맨 위 = 핵심 요약), 예전 화면은 그 아래 '하위 탭'으로
SUBNAV = {"🟢 스윙 매매": ["🟢 오늘의 매수", "🔍 종목 상세"],
          "🌍 시장·금리": ["🧭 시장 국면 (참고)", "💵 금리 국면", "🧺 금리별 유리한 자산"]}
SUBKEY = {"🟢 스윙 매매": "sub_swing", "🌍 시장·금리": "sub_macro"}
SUB_LABEL = {"🟢 오늘의 매수": "📋 오늘의 매수 목록", "🔍 종목 상세": "🔍 종목별 상세 분석",
             "🧭 시장 국면 (참고)": "🧭 시장 국면 근거", "💵 금리 국면": "💵 금리 근거", "🧺 금리별 유리한 자산": "🧺 금리별 유리한 자산"}
_OLD2GRP = {sub: grp for grp, subs in SUBNAV.items() for sub in subs}
if st.session_state.get("nav") in _OLD2GRP:          # 예전 화면 이름(바로 가기 버튼 등)으로 오면 → 묶음 탭 + 하위 탭
    _o = st.session_state["nav"]
    st.session_state[SUBKEY[_OLD2GRP[_o]]] = _o
    st.session_state["nav"] = _OLD2GRP[_o]   # 포지션 관리 · 자금 흐름 탭은 숨김 (2026-11-24, 코드는 남겨 둠)
REF_TABS = ["📈 국내 주식 (KOSPI)", "🦅 미국 주식 (US Stock)", "🪙 암호화폐 (Crypto)", "📊 미국 ETF (US ETF)", "🥇 금·은 원자재 (Commodities)"]
if st.session_state.get("nav") not in NAV:
    st.session_state["nav"] = NAV[0]
nav = st.sidebar.radio("화면", NAV, key="nav",
                       help="매매 순서: 텔레그램 알림 → 🟢 오늘의 매수 → 🔍 종목 상세 → 주문 → 체결 즉시 손절 조건주문")
GROUP_TOP = st.container()                         # 묶음 탭의 핵심 요약 (아래 화면 코드에서 채움)


def _title(text):
    """묶음 탭 안의 하위 화면은 제목을 한 단계 작게 (맨 위 큰 제목은 묶음 이름)"""
    (st.subheader if nav in SUBNAV else st.title)(text)


if nav == "📚 참고 시장 (전문가)":
    market_choice = st.sidebar.selectbox("시장 (참고·전문가용 차트)", REF_TABS, key="nav_ref")
elif nav in SUBNAV:
    _sub = st.radio("자세히 보기", SUBNAV[nav], horizontal=True, key=SUBKEY[nav], format_func=lambda x: SUB_LABEL.get(x, x),
                    label_visibility="collapsed")
    market_choice = "🔰 쉬운 보기 (Beginner)" if _sub == "🔍 종목 상세" else _sub
else:
    market_choice = nav

# ---------- 자금 관리: 결론 배너 · 사다리 · 포지션 관리가 함께 사용 ----------
st.sidebar.divider()
def _qp_num(key, default, lo, hi):
    """주소창(?eq=...&risk=...)에 저장된 설정 읽기 — 새로고침·재방문해도 유지 (북마크 권장)"""
    try:
        v = float(st.query_params.get(key, default))
        return v if lo <= v <= hi else default
    except Exception:
        return default


def account_rules(risk):
    """1회 손실 %에 맞춘 계좌 정지 규칙 (v1.0 견고성 검증 · 실전 대상 신호 7년 계좌 시뮬레이션 기준)
    월 정지 = 1회 손실의 5배(3~10%) · 중단선 = 전략이 정상이어도 걸릴 확률이 10% 안팎이 되는 낙폭"""
    month = max(3.0, min(10.0, 5 * risk))
    mdd = 15 if risk <= 0.5 else 25 if risk <= 1.0 else 30 if risk <= 1.5 else 35 if risk <= 2.0 else 40
    typical = 10 if risk <= 0.5 else 17 if risk <= 1.0 else 22 if risk <= 1.5 else 26 if risk <= 2.0 else None
    return month, mdd, typical


# 자금 설정: 🟢 오늘의 매수 화면의 '투자 자산 · 1회 손실 한도' 입력값을 주소(?eq= · ?risk=)에 저장해서 모든 화면이 같이 씀
#   (처음 열 때 기본값 100만 원 · 2%)
EQUITY_DEFAULT, RISK_DEFAULT = 1_000_000.0, 2.0
EQUITY = _qp_num("eq", EQUITY_DEFAULT, 10_000.0, 1e13)
RISK_PER_TRADE = _qp_num("risk", RISK_DEFAULT, 0.25, 5.0)
SIZE_MODE = "v11"                                   # v1.1: 1차에 한 번에 · 2% 기준 수량 (사이드바 선택 없음)
US_QTY_DEC = 0                                      # 미국 소수점 매수 안 함 (토스 소수점은 시장가만 → 시가 + 상한 지정가 주문과 안 맞음)
st.sidebar.caption(f"🔖 앱 버전 {APP_VERSION}")
TF_OPTIONS = ["15분", "1시간", "4시간", "1일", "주봉", "월봉"]

# ---------- 사이드바 하단: 선택한 트레이딩 룸에 맞는 매크로 지표만 표시 ----------
BTC_DOM, FNG = None, None      # 암호화폐 탭에서만 조회 (탭 본문에서도 사용)

def _sidebar_krw():
    st.sidebar.metric("USD/KRW 환율", f"₩{KRW_RATE:,.0f}")
    st.sidebar.caption(f"환율 출처: {KRW_SRC}")


VIX_BANDS = [(15, "😌 매우 평온", "낙관이 강한 때. 오히려 방심하기 쉬운 구간"),
             (20, "🙂 평온", "평소 수준 (장기 평균 약 19~20)"),
             (30, "😟 불안", "조정장에서 흔한 수준. 하루 1~2% 출렁임이 잦음"),
             (40, "😨 공포", "급락장. 하루 2~3%씩 흔들리는 날이 많음"),
             (999, "😱 극단 공포", "2008 금융위기·2020 코로나 급락 같은 패닉 (최고 80대)")]


def _vix_note(lt=False):
    """사이드바 VIX 아래 짧은 설명 — 지금 값이 어느 구간인지 + 구간표 (+ 장기 투자 탭이면 활용법)"""
    v = get_vix()[0]
    now = ""
    if isinstance(v, (int, float)):
        lo = 0
        for hi, lab, desc in VIX_BANDS:
            if v < hi:
                now = f"**지금 {v:.1f} → {lab}** · S&P 500이 하루 약 ±{v / 16:.1f}% 움직일 것으로 보는 상태\n\n"
                break
            lo = hi
    rows = "\n".join(f"- {'~' if i == 0 else f'{VIX_BANDS[i - 1][0]}~'}{'' if hi == 999 else hi} {lab}: {desc}"
                      .replace("~999", "") for i, (hi, lab, desc) in enumerate(VIX_BANDS))
    rows = rows.replace("- 40~ ", "- 40 이상 ").replace("- ~15 ", "- 15 미만 ")
    txt = ("**VIX(공포 지수)** = S&P 500 옵션 가격에 담긴 '앞으로 30일 동안 얼마나 출렁일지'에 대한 시장의 예상. "
           "VIX ÷ 16 ≈ 하루 예상 변동폭(%).\n\n" + now + rows)
    if lt:
        txt += ("\n\n**장기 투자에서는** 판정 점수에 넣지 않고, 🟢 종목의 분할 매수 속도만 조절하는 데 참고: "
                "30 이상이면 2·3차 가격(−10~15%)이 금방 올 수 있으니 1차만 사고 기다리기 · "
                "20 아래라고 '안전하니 한 번에 다 사기'는 금물.")
    st.sidebar.caption(txt.replace("~", "\\~"))        # 마크다운에서 ~ 두 개가 취소선이 되지 않게

st.sidebar.divider()
st.sidebar.markdown("##### 🌍 매크로 지표")

_sidebar_krw()                                      # 모든 화면: 환율 · VIX (+ 아래 코인 공포·탐욕)
_macro_metric("VIX 변동성 지수", get_vix(), "{:.2f}", "{:+.2f}", delta_color="inverse")
_vix_note(lt=(market_choice == "🌱 장기 투자 (위성)"))
if market_choice == "🪙 암호화폐 (Crypto)":
    BTC_DOM = get_btc_dominance()
    FNG = get_fear_greed()                          # 탭 본문에서 씀 (사이드바 표시는 아래 공통 지수로)
    st.sidebar.metric("BTC 도미넌스", f"{BTC_DOM:.2f}%" if BTC_DOM is not None else "N/A")
elif market_choice in ("📊 미국 ETF (US ETF)", "🌊 자금 흐름 (Money Flow)", "💵 금리 국면", "🧺 금리별 유리한 자산"):
    _macro_metric("미국 10년물 국채 금리", get_us10y(), "{:.2f}%", "{:+.2f}%p", delta_color="inverse")
if market_choice in ("🥇 금·은 원자재 (Commodities)", "🌊 자금 흐름 (Money Flow)"):
    _macro_metric("달러 인덱스 (DXY)", get_dxy(), "{:.2f}", "{:+.2f}", delta_color="inverse")


@st.cache_data(ttl=3600, show_spinner=False)
def get_crypto_fng():
    """가상화폐 공포·탐욕 지수 (alternative.me, 비트코인 시장 기준, 하루 1번 갱신). (값, 전일 대비, 영문 단계) · 실패 시 None"""
    try:
        d = requests.get("https://api.alternative.me/fng/?limit=2", timeout=10).json()["data"]
        v = int(d[0]["value"])
        return v, (v - int(d[1]["value"]) if len(d) > 1 else None), d[0].get("value_classification", "")
    except Exception:
        return None


def _fng_label(v):
    return "😱 극단적 공포" if v <= 24 else "😨 공포" if v <= 44 else "😐 중립" if v <= 55 else "🙂 탐욕" if v <= 74 else "🤑 극단적 탐욕"


_fng = get_crypto_fng()
if _fng:
    st.sidebar.metric("🪙 가상화폐 공포·탐욕 지수", f"{_fng[0]} · {_fng_label(_fng[0])}",
                      f"{_fng[1]:+d} (전일 대비)" if _fng[1] is not None else None, delta_color="off")
else:
    st.sidebar.metric("🪙 가상화폐 공포·탐욕 지수", "N/A")
st.sidebar.caption("**공포·탐욕 지수**(0~100): 코인 가격 변동성·거래량·SNS·비트코인 비중 등을 섞은 투자 심리 점수 · "
                   "0–24 극단적 공포(투매, 역사적으로 싸게 살 기회였던 경우가 많음) · 25–44 공포 · 45–55 중립 · 56–74 탐욕 · "
                   "75–100 극단적 탐욕(과열, 추격 매수 주의) · 출처 alternative.me")
st.sidebar.caption("조회 실패 시 N/A로 표시되며, 국면 점수에는 반영하지 않습니다.")


# >>> REGIME BEGIN (backtest/regime_validate.py가 이 구간을 그대로 읽어 씀 — 표시는 지우지 마세요)
# ==========================================
# 🧭 시장 국면 (참고) v2 — 가격 지표(70%)와 매크로 지표(30%)로 상승장·조정·하락장을 판정하고,
#    과거 하락장이 다시 온다면 이 판정이 언제 알려 줬을지 그 당시 데이터만으로 재현
#    · 매수 판정에는 쓰지 않음 (참고용) · 기준값은 미리 고정하고 과거 결과를 보고 바꾸지 않음
#    · 세 시장(S&P 500 · 나스닥 · 코스피)에 같은 기준을 그대로 적용 → 한 시장에만 맞춘 판정인지 교차 확인
#    · v2 (2026-11-24): 코스피 −45%를 '상승장'으로 본 오판 수정 — 가격 70%/매크로 30% · 200일선 아래면 기울기와 무관하게 감점 ·
#      50일선 추세 추가 · 52주 고점 대비 −20%면 상승장 금지 · 원화 강세 가산점 제거 · 국내 업종 ETF 시장 폭 · 하락장 빠른 탈출
#      값은 모두 보편적인 상수(50·200일, −20%)만 씀. 미국으로 확인하고 코스피는 한 번만 채점
# ==========================================
RG_MARKETS = {"🇺🇸 S&P 500": "^GSPC", "🇺🇸 나스닥": "^IXIC", "🇰🇷 코스피": "^KS11"}
RG_GLOBAL = ["^VIX", "^VIX3M", "HYG", "IEF", "^TNX", "^IRX", "KRW=X"]
RG_SECTORS = ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU"]      # 1998년 말부터 있는 미국 업종 ETF 9개
RG_KR_SECTORS = ["091160.KS", "091170.KS", "091180.KS", "102970.KS", "117460.KS", "117680.KS", "117700.KS", "266420.KS", "305720.KS"]
#   KODEX 반도체 · 은행 · 자동차 · 증권 · 에너지화학 · 철강 · 건설 · 헬스케어 · 2차전지산업 (2006년~, 못 받는 ETF는 빼고 3개 이상일 때만 사용)
RG_VERSION = "v2"         # 저장된 계산 결과(12시간)를 로직 버전별로 구분 — 로직을 바꾸면 이 값을 올리세요
RG_W_PRICE = 0.70         # 가격 지표 묶음 비중 (나머지 0.30 = 매크로·심리 묶음)
RG_STATE = {"BULL": ("🟢 상승장", "#2e7d32"), "NEUTRAL": ("🟡 조정·중립", "#f9a825"),
            "RISK": ("🟠 하락장 진입 위험", "#ef6c00"), "BEAR": ("🔴 하락장", "#c62828")}
RG_SMOOTH = 10            # 종합 점수 10일 평균 (하루짜리 흔들림 무시)
RG_BULL, RG_RISK, RG_BEAR = 0.34, -0.20, -0.50      # 종합 점수(−1~+1) 기준: 이상 상승장 · 이하 위험 · 이하 하락장
RG_FWD = 126              # 이후 6개월(거래일)
RG_BEAR_DD, RG_CORR_DD = 0.20, 0.10                   # 고점 대비 −20% 이상 = 하락장 · −10~−20% = 조정
RG_PRICE = ["장기 추세", "중기 추세", "모멘텀", "시장 폭"]
RG_MACRO = ["공포 심리", "신용", "경기", "환율"]
RG_RULES = [
    ("장기 추세", "[가격] 200일선 위 + 200일선 상승(20일) → 🟢 · 위 + 하락 → ⚪ · 아래 + 하락 → 🔴 · 아래 + 아직 상승 → 🔴 절반(−0.5)"),
    ("중기 추세", "[가격] 50일선 위 + 50일선 상승(10일) → 🟢 · 아래 + 하락 → 🔴 · 그 밖 ⚪"),
    ("모멘텀", "[가격] 12개월(252일) 수익률 플러스 → 🟢 · 마이너스 → 🔴"),
    ("시장 폭", "[가격] 업종 ETF 중 200일선 위 비율 60% 이상 → 🟢 · 30% 이하 → 🔴 (미국 업종 ETF 9개 / 국내 KODEX 업종 ETF, 2006년~)"),
    ("공포 심리", "[매크로] 미국: VIX 20 미만 → 🟢 · 30 초과 또는 VIX > 3개월 VIX(역전) → 🔴 / 국내: 코스피 20일 변동성(연율) 18% 미만 → 🟢 · 30% 초과 → 🔴"),
    ("신용", "[매크로] 하이일드 채권 ÷ 7~10년 국채 비율이 200일선 위 + 상승 → 🟢 · 아래 + 하락 → 🔴 (2007년~)"),
    ("경기", "[매크로] 미국 10년 − 3개월 금리차 0.5%p 초과 → 🟢 · 0 미만(역전) → 🔴"),
    ("환율", "[매크로] 원·달러가 200일선 위 + 60일 +5% 넘게 급등 → 🔴 · 그 밖 ⚪ (원화 강세 가산점 없음 · 코스피만)"),
]
RG_OVERRIDES = [
    "종합 점수 = 가격 묶음 평균 × 0.7 + 매크로 묶음 평균 × 0.3 (한쪽 묶음이 없으면 있는 쪽만) → 10일 평균",
    "52주 고점 대비 −20% 이상 빠져 있으면 점수가 높아도 🟢 상승장으로 판정하지 않음 (🟡까지만)",
    "🔴 하락장이어도 지수가 50일선 위 + 50일선 상승(10일)이면 바로 🟡 조정·중립으로 올림 (하락장 빠른 탈출)",
]


@st.cache_data(ttl=43200, show_spinner=False)
def rg_download(ver=RG_VERSION):
    """지수·변동성·채권·금리·환율·업종 ETF의 전체 기간 일봉 종가 (12시간 저장). {티커: Series}"""
    tick = list(RG_MARKETS.values()) + RG_GLOBAL + RG_SECTORS + RG_KR_SECTORS
    out = {}
    try:
        big = yf.download(tick, period="max", interval="1d", group_by="ticker", auto_adjust=True,
                          progress=False, threads=True, timeout=60)
    except Exception:
        big = None
    for t in tick:
        s = None
        try:
            if big is not None and isinstance(big.columns, pd.MultiIndex) and t in big.columns.get_level_values(0):
                s = big[t]["Close"].dropna()
        except Exception:
            s = None
        if (s is None or len(s) < 300) and t not in RG_KR_SECTORS:     # 국내 ETF는 묶음에서 못 받으면 건너뜀 (느려지지 않게)
            try:
                d = yf.download(t, period="max", interval="1d", auto_adjust=True, progress=False, timeout=30)
                c = d["Close"]
                s = (c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c).dropna()
            except Exception:
                s = None
        if s is not None and len(s):
            idx = pd.DatetimeIndex(pd.to_datetime(s.index))
            if idx.tz is not None:
                idx = idx.tz_localize(None)                 # 현지 날짜 유지
            out[t] = pd.Series(np.asarray(s, dtype=float), index=idx.normalize()).groupby(level=0).last()
    return out


def _rg_align(s, dates, lag):
    """다른 시장 데이터를 이 시장 날짜에 맞춤. lag=True면 '전날까지 나온 값'만 씀 (코스피 날 t에는 미국 t일 종가를 아직 모름)"""
    if s is None or s.empty:
        return pd.Series(np.nan, index=dates)
    s = s.copy()
    if lag:
        s.index = s.index + pd.Timedelta(days=1)
    return s.reindex(s.index.union(dates)).ffill(limit=7).reindex(dates)


def _rg_vote(bull, bear, valid):
    v = pd.Series(0.0, index=bull.index)
    v[bull.fillna(False).astype(bool)] = 1.0
    v[bear.fillna(False).astype(bool)] = -1.0
    v[~valid.fillna(False).astype(bool)] = np.nan
    return v


def _rg_breadth(data, tickers, dates, need):
    """업종 ETF 중 200일선 위 비율 (그날까지 데이터만). 쓸 수 있는 ETF가 need개 미만이면 없음"""
    ab, n_ok = pd.Series(0.0, index=dates), pd.Series(0.0, index=dates)
    for t in tickers:
        s = data.get(t)
        if s is None or len(s) < 220:
            continue
        m200 = s.rolling(200, min_periods=200).mean()
        a = _rg_align((s > m200).astype(float).where(m200.notna()), dates, lag=False)
        ab += a.fillna(0)
        n_ok += a.notna().astype(float)
    return (ab / n_ok).where(n_ok >= need)


def rg_build(data, mk):
    """시장 하나의 날짜별 지표 표(votes)·값(vals)·종합 점수·상태. 모든 계산은 그날까지의 데이터만 사용"""
    px = data.get(RG_MARKETS[mk])
    if px is None or len(px) < 300:
        return None
    px = px[px > 0]
    dates = px.index
    kr = mk.endswith("코스피")
    g = {t: _rg_align(data.get(t), dates, lag=kr) for t in RG_GLOBAL}
    votes, vals = pd.DataFrame(index=dates), pd.DataFrame(index=dates)
    ma = px.rolling(200, min_periods=200).mean()
    sl = ma / ma.shift(20) - 1
    lt = pd.Series(0.0, index=dates)
    lt[(px > ma) & (sl > 0)] = 1.0
    lt[(px < ma) & (sl < 0)] = -1.0
    lt[(px < ma) & (sl >= 0)] = -0.5                     # 200일선이 아직 올라가도 그 아래면 감점 (폭등 뒤 폭락 대비)
    votes["장기 추세"] = lt.where(ma.notna() & sl.notna())
    vals["장기 추세"] = (px / ma - 1) * 100
    m50 = px.rolling(50, min_periods=50).mean()
    s50 = m50 / m50.shift(10) - 1
    votes["중기 추세"] = _rg_vote((px > m50) & (s50 > 0), (px < m50) & (s50 < 0), m50.notna() & s50.notna())
    vals["중기 추세"] = (px / m50 - 1) * 100
    r12 = px / px.shift(252) - 1
    votes["모멘텀"] = _rg_vote(r12 > 0, r12 < 0, r12.notna())
    vals["모멘텀"] = r12 * 100
    share = _rg_breadth(data, RG_KR_SECTORS, dates, 3) if kr else _rg_breadth(data, RG_SECTORS, dates, 6)
    votes["시장 폭"] = _rg_vote(share >= 0.6, share <= 0.3, share.notna())
    vals["시장 폭"] = share * 100
    if not kr:
        vix, v3 = g["^VIX"], g["^VIX3M"]
        inv = (vix / v3 > 1.0) & v3.notna()
        votes["공포 심리"] = _rg_vote((vix < 20) & ~inv, (vix > 30) | inv, vix.notna())
        vals["공포 심리"] = vix
    else:
        rv = np.log(px).diff().rolling(20, min_periods=20).std() * np.sqrt(252)
        votes["공포 심리"] = _rg_vote(rv < 0.18, rv > 0.30, rv.notna())
        vals["공포 심리"] = rv * 100
    cr = g["HYG"] / g["IEF"]
    cma = cr.rolling(200, min_periods=200).mean()
    csl = cma / cma.shift(20) - 1
    votes["신용"] = _rg_vote((cr > cma) & (csl > 0), (cr < cma) & (csl < 0), cma.notna() & csl.notna())
    vals["신용"] = (cr / cma - 1) * 100
    spr = g["^TNX"] - g["^IRX"]
    votes["경기"] = _rg_vote(spr > 0.5, spr < 0, spr.notna())
    vals["경기"] = spr
    if kr:
        fx = g["KRW=X"]
        fma = fx.rolling(200, min_periods=200).mean()
        f60 = fx / fx.shift(60) - 1
        votes["환율"] = _rg_vote(pd.Series(False, index=dates), (fx > fma) & (f60 > 0.05), fma.notna() & f60.notna())
        vals["환율"] = f60 * 100
    pv = votes[[c for c in RG_PRICE if c in votes]].mean(axis=1, skipna=True)
    mv = votes[[c for c in RG_MACRO if c in votes]].mean(axis=1, skipna=True)
    raw = (RG_W_PRICE * pv + (1 - RG_W_PRICE) * mv).where(pv.notna() & mv.notna(), pv.fillna(mv))
    n_av = votes.notna().sum(axis=1)
    raw = raw.where(n_av >= 2)
    score = raw.rolling(RG_SMOOTH, min_periods=1).mean().where(raw.notna())
    st_ = np.where(score >= RG_BULL, "BULL", np.where(score <= RG_BEAR, "BEAR", np.where(score <= RG_RISK, "RISK", "NEUTRAL")))
    dd52 = px / px.rolling(252, min_periods=1).max() - 1
    st_ = np.where((st_ == "BULL") & (dd52 <= -RG_BEAR_DD).to_numpy(), "NEUTRAL", st_)          # −20% 넘게 빠져 있으면 상승장 금지
    fast = ((px > m50) & (s50 > 0)).to_numpy()
    st_ = np.where((st_ == "BEAR") & fast, "NEUTRAL", st_)                                      # 하락장 빠른 탈출
    state = pd.Series(st_, index=dates).where(score.notna())
    dd = px / px.cummax() - 1
    return dict(px=px, votes=votes, vals=vals, score=score, state=state, n_av=n_av, dd=dd, dd52=dd52)


def rg_episodes(px, min_dd=RG_CORR_DD):
    """고점 → 바닥 → 고점 회복 한 바퀴씩. 고점 대비 min_dd 이상 빠진 구간만 (마지막은 진행 중일 수 있음)"""
    v, ix = px.to_numpy(float), px.index
    eps, pk_i, tr_i = [], 0, 0
    for i in range(1, len(v)):
        if v[i] >= v[pk_i]:
            if v[tr_i] / v[pk_i] - 1 <= -min_dd:
                eps.append(dict(peak=ix[pk_i], trough=ix[tr_i], rec=ix[i], dd=v[tr_i] / v[pk_i] - 1))
            pk_i = tr_i = i
        elif v[i] < v[tr_i]:
            tr_i = i
    if v[tr_i] / v[pk_i] - 1 <= -min_dd:
        eps.append(dict(peak=ix[pk_i], trough=ix[tr_i], rec=None, dd=v[tr_i] / v[pk_i] - 1))
    return eps


def rg_replay(b, ep):
    """과거 하락(조정) 구간 하나를 그 당시 판정으로 재현"""
    px, st_ = b["px"], b["state"]
    end = ep["rec"] or px.index[-1]
    seg = st_.loc[ep["peak"]:end]
    pk_px, tr_px = px.loc[ep["peak"]], px.loc[ep["trough"]]

    def first(states, start, stop=None):
        s = st_.loc[start:stop] if stop is not None else st_.loc[start:]
        hit = s[s.isin(states)]
        return hit.index[0] if len(hit) else None

    fb = first({"BEAR"}, ep["peak"], end)
    fr = first({"RISK", "BEAR"}, ep["peak"], end)
    g_after_tr = first({"BULL"}, ep["trough"] + pd.Timedelta(days=1))
    n_after_tr = first({"NEUTRAL", "BULL"}, ep["trough"] + pd.Timedelta(days=1))
    g_after_fb = first({"BULL"}, fb + pd.Timedelta(days=1)) if fb is not None else None
    out = dict(peak=ep["peak"], trough=ep["trough"], rec=ep["rec"], dd=ep["dd"], ongoing=ep["rec"] is None,
               state_at_peak=st_.get(ep["peak"]), n_ind=int(b["n_av"].get(ep["peak"], 0)), known=seg.notna().any(),
               fb=fb, fr=fr, g=g_after_tr)
    for k, f in (("fb", fb), ("fr", fr)):
        if f is not None:
            out[k + "_days"] = (f - ep["peak"]).days
            out[k + "_dd"] = px.loc[f] / pk_px - 1
            out[k + "_before_trough"] = f <= ep["trough"]
            out[k + "_avoid"] = (tr_px / px.loc[f] - 1) if f <= ep["trough"] else None
    if g_after_tr is not None:
        out["g_days"] = (g_after_tr - ep["trough"]).days
        out["g_gain"] = px.loc[g_after_tr] / tr_px - 1
    if n_after_tr is not None and fr is not None:
        out["n_days"] = (n_after_tr - ep["trough"]).days
        out["n_gain"] = px.loc[n_after_tr] / tr_px - 1
    if fb is not None and g_after_fb is not None:
        out["whipsaw"] = px.loc[g_after_fb] / px.loc[fb] - 1       # 🔴에 팔고 🟢에 다시 샀다면 (+면 더 비싸게 다시 산 것)
    return out


def rg_base_rates(b):
    """상태별: 이후 6개월 평균 수익률 · 6개월 안에 −20% 넘게 빠질 확률 · 그 상태였던 날 비율"""
    px, st_ = b["px"], b["state"]
    v = px.to_numpy(float)
    n = len(v)
    fwd = np.full(n, np.nan)
    fmin = np.full(n, np.nan)
    for i in range(n - RG_FWD):
        fwd[i] = v[i + RG_FWD] / v[i] - 1
        fmin[i] = v[i + 1:i + RG_FWD + 1].min() / v[i] - 1
    df = pd.DataFrame(dict(state=st_.to_numpy(), fwd=fwd, crash=fmin <= -RG_BEAR_DD)).dropna(subset=["state", "fwd"])
    rows = []
    for k, (lab, _c) in RG_STATE.items():
        x = df[df["state"] == k]
        rows.append({"상태": lab, "날 비율": f"{len(x) / max(1, len(df)) * 100:.0f}%",
                     "이후 6개월 평균 수익률": f"{x['fwd'].mean() * 100:+.1f}%" if len(x) else "-",
                     "6개월 안에 −20% 넘게 빠질 확률": f"{x['crash'].mean() * 100:.0f}%" if len(x) else "-", "날 수": len(x)})
    rows.append({"상태": "전체 (비교 기준)", "날 비율": "100%", "이후 6개월 평균 수익률": f"{df['fwd'].mean() * 100:+.1f}%",
                 "6개월 안에 −20% 넘게 빠질 확률": f"{df['crash'].mean() * 100:.0f}%", "날 수": len(df)})
    return pd.DataFrame(rows)


@st.cache_data(ttl=43200, show_spinner=False)
def rg_analyze(mk, ver=RG_VERSION):
    data = rg_download(ver)
    b = rg_build(data, mk)
    if b is None:
        return None
    eps = [rg_replay(b, e) for e in rg_episodes(b["px"])]
    return dict(b=b, eps=eps, base=rg_base_rates(b), avail={t: (data[t].index[0] if t in data else None)
                                                            for t in list(RG_MARKETS.values()) + RG_GLOBAL})


def _rg_pct(x, d=0):
    return "-" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x * 100:+.{d}f}%"


def _rg_vote_icon(v):
    return "⚪ 없음" if v is None or not np.isfinite(v) else ("🟢" if v > 0 else "🔴" if v <= -1 else "🔴 절반" if v < 0 else "⚪")


def _rg_now_text(k, x, kr=False):
    if x is None or not np.isfinite(x):
        return "-"
    return {"장기 추세": f"200일선 대비 {x:+.1f}%", "중기 추세": f"50일선 대비 {x:+.1f}%", "모멘텀": f"12개월 {x:+.1f}%",
            "시장 폭": f"200일선 위 업종 {x:.0f}%",
            "공포 심리": (f"20일 변동성 {x:.0f}%" if kr else f"VIX {x:.1f}"), "신용": f"비율 200일선 대비 {x:+.1f}%",
            "경기": f"금리차 {x:+.2f}%p", "환율": f"60일 {x:+.1f}%"}.get(k, f"{x:.2f}")


RG_SHORT = {"BULL": "큰 하락 신호 없음", "NEUTRAL": "오르내리는 구간 · 하락장 신호는 아직", "RISK": "하락장 위험 신호가 여러 개", "BEAR": "하락장 신호가 대부분 켜짐"}
RG_PLAIN = {
    "BULL": "가격 흐름, 투자 심리, 경제 신호가 대체로 좋아요. 큰 하락장 신호는 보이지 않아요.",
    "NEUTRAL": "좋은 신호와 나쁜 신호가 섞여 있어요. 쉬어 가거나 조정받는 구간이고, 아직 큰 하락장 신호는 아니에요.",
    "RISK": "하락장으로 이어질 수 있는 신호가 여러 개 켜졌어요. 과거에는 이 단계에서 더 빠진 경우도, 다시 회복한 경우도 있었어요.",
    "BEAR": "하락장 신호가 대부분 켜졌어요. 과거에는 이런 때 추가 하락이 잦았어요 (아래 ③ 참고).",
}


def rg_groups(b, mk):
    """지표 8개를 세 묶음(가격 흐름 · 투자 심리 · 경제·돈 흐름)의 쉬운 말로"""
    last = b["votes"].index[-1]
    v, x = b["votes"].loc[last], b["vals"].loc[last]
    kr = mk.endswith("코스피")

    def ok(k):
        return k in v and np.isfinite(v[k])

    def word(avg, words):
        """화면 문구용: 평균이 +0.5 이상(절반 넘게 좋음)이어야 좋음, −0.5 이하여야 나쁨 — 하나만 좋거나 나빠서는 단정하지 않음"""
        if avg is None or not np.isfinite(avg):
            return "⚪", "정보 없음"
        return ("🟢", words[0]) if avg >= 0.5 else (("🔴", words[2]) if avg <= -0.5 else ("🟡", words[1]))

    def tally(vs):
        return f"🟢 {sum(1 for a in vs if a > 0)} · ⚪ {sum(1 for a in vs if a == 0)} · 🔴 {sum(1 for a in vs if a < 0)}"

    pv = [v[k] for k in RG_PRICE if ok(k)]
    why = []
    if ok("장기 추세"):
        why.append(f"200일(약 10개월) 평균보다 {'위' if x['장기 추세'] > 0 else '아래'} ({x['장기 추세']:+.0f}%)")
    if ok("중기 추세"):
        why.append(f"50일(약 2개월) 평균보다 {'위' if x['중기 추세'] > 0 else '아래'}")
    if ok("모멘텀"):
        why.append(f"1년 전보다 {x['모멘텀']:+.0f}%")
    if ok("시장 폭"):
        why.append(f"업종 {x['시장 폭']:.0f}%가 상승 추세")
    i1, w1 = word(np.mean(pv) if pv else None, ("좋음", "보통", "나쁨"))
    if pv:
        why.insert(0, f"[{tally(pv)}]")
    if ok("공포 심리"):
        f = v["공포 심리"]
        i2, w2 = ("🟢", "차분함") if f > 0 else (("🔴", "공포") if f < 0 else ("🟡", "다소 불안"))
        why2 = (f"하루 출렁임(20일 기준, 연율) {x['공포 심리']:.0f}% — 18% 아래면 차분, 30% 위면 공포" if kr
                else f"공포 지수(VIX) {x['공포 심리']:.0f} — 20 아래면 차분, 30 위면 공포")
    else:
        i2, w2, why2 = "⚪", "정보 없음", "-"
    mv = [v[k] for k in ("신용", "경기", "환율") if ok(k)]
    why3 = []
    if ok("신용"):
        why3.append("회사채 시장 " + ("안정" if v["신용"] > 0 else "불안" if v["신용"] < 0 else "보통"))
    if ok("경기"):
        why3.append("장단기 금리 " + ("정상" if v["경기"] > 0 else "역전(경기 둔화 신호)" if v["경기"] < 0 else "평평함"))
    if ok("환율"):
        why3.append("원·달러 " + ("급등(외국인 이탈 압력)" if v["환율"] < 0 else "급등 없음"))
    i3, w3 = word(np.mean(mv) if mv else None, ("안정", "보통", "위험"))
    if mv:
        why3.insert(0, f"[{tally(mv)}]")
    return [("📈 가격 흐름", i1, w1, " · ".join(why) or "-"), ("😨 투자 심리", i2, w2, why2),
            ("🏦 경제·돈 흐름", i3, w3, " · ".join(why3) or "-")]


def rg_trust(r, mk):
    """과거 재현 결과를 쉬운 문장 몇 줄로"""
    eps = r["eps"]
    bears = [e for e in eps if e["dd"] <= -RG_BEAR_DD and e["known"] and not e["ongoing"]]
    caught = [e for e in bears if e["fb"] is not None and e.get("fb_before_trough")]
    corr = [e for e in eps if -RG_BEAR_DD < e["dd"] <= -RG_CORR_DD and e["known"] and not e["ongoing"]]
    fa = sum(1 for e in corr if e["fb"] is not None)
    L = []
    if bears:
        L.append(f"- 과거 하락장(20% 넘게 빠진 때) **{len(bears)}번 중 {len(caught)}번**을 바닥 전에 🔴로 알려 줬어요.")
        if caught:
            L.append(f"- 다만 **늦게** 알려 줘요: 보통 최고점에서 **{abs(np.median([e['fb_dd'] for e in caught])) * 100:.0f}% 빠진 뒤** "
                     f"(약 {np.median([e['fb_days'] for e in caught]) / 30:.0f}개월 뒤)에 떴고, 그 뒤로 **{abs(np.median([e['fb_avoid'] for e in caught])) * 100:.0f}% 더** 빠졌어요.")
    if corr:
        L.append(f"- 하락장이 아니었던 조정 {len(corr)}번 중 **{fa}번은 잘못 🔴**를 띄웠어요.")
    try:
        tb = r["base"].set_index("상태")
        pb = tb.at[RG_STATE["BEAR"][0], "6개월 안에 −20% 넘게 빠질 확률"]
        pa = tb.at["전체 (비교 기준)", "6개월 안에 −20% 넘게 빠질 확률"]
        L.append(f"- 🔴일 때 그 뒤 6개월 안에 20% 넘게 더 빠진 경우 **{pb}** (평소 {pa}).")
    except Exception:
        pass
    L.append("- 👉 **한마디로**: 하락장의 시작이나 바닥을 맞히는 도구는 아니에요. '지금 위험이 큰 구간인지'를 조금 늦게라도 알려 주는 참고 신호예요.")
    if mk.endswith("코스피"):
        L.append("- ※ 코스피는 2026년 오판을 보고 고친 판정이라, 과거 성적이 실제보다 좋아 보일 수 있어요.")
    return L


def render_regime():
    _title("🧭 시장 국면 (참고)")
    st.caption("주식시장이 지금 **오르는 시기인지, 쉬어 가는 시기인지, 크게 빠지는 시기인지**를 신호등으로 보여 줘요. "
               "**참고용**이에요.")
    with st.spinner("지수·채권·금리·환율 전체 기간 데이터를 불러오는 중... (처음 한 번 1~2분 · 12시간 저장)"):
        res = {mk: rg_analyze(mk, RG_VERSION) for mk in RG_MARKETS}
    if not any(res.values()):
        st.error("지수 데이터를 받지 못했어요. 잠시 뒤 다시 열어 주세요.")
        return
    cols = st.columns(len(RG_MARKETS))
    for c, (mk, r) in zip(cols, res.items()):
        with c:
            if not r:
                st.warning(f"{mk}: 데이터 없음")
                continue
            b = r["b"]
            k = b["state"].dropna().iloc[-1]
            lab, colr = RG_STATE[k]
            since = b["state"][b["state"] != k].last_valid_index()
            days = (b["state"].index[-1] - since).days if since is not None else None
            st.markdown(f"<div style='background:{colr};padding:12px 14px;border-radius:12px;color:white'>"
                        f"<div style='font-size:0.9em;opacity:0.9'>{mk} · {b['px'].index[-1]:%m/%d}</div>"
                        f"<div style='font-size:1.35em;font-weight:700'>{lab}</div>"
                        f"<div style='font-size:0.9em'>{RG_SHORT[k]}</div>"
                        f"<div style='font-size:0.8em;opacity:0.9'>최고점 대비 {b['dd'].iloc[-1] * 100:.0f}%"
                        + (f" · {days}일째" if days is not None else "") + "</div></div>", unsafe_allow_html=True)
    st.write("")
    mk = st.radio("어느 시장을 볼까요?", list(RG_MARKETS), horizontal=True, key="rg_mk")
    r = res.get(mk)
    if not r:
        st.warning("이 시장 데이터를 받지 못했어요.")
        return
    b, eps = r["b"], r["eps"]

    k_now = b["state"].dropna().iloc[-1]
    lab_now, col_now = RG_STATE[k_now]
    dd_all, dd52 = b["dd"].iloc[-1], b["dd52"].iloc[-1]
    st.subheader("① 지금 상태")
    st.markdown(f"<div style='border-left:6px solid {col_now};padding:10px 14px;background:rgba(127,127,127,0.08);border-radius:6px'>"
                f"<div style='font-size:1.2em;font-weight:700'>{mk} — {lab_now}</div>"
                f"<div style='margin-top:4px'>{RG_PLAIN[k_now]}</div>"
                f"<div style='margin-top:6px;opacity:0.8;font-size:0.9em'>지금 지수는 역대 최고점보다 {abs(dd_all) * 100:.0f}% · "
                f"최근 1년 최고점보다 {abs(dd52) * 100:.0f}% 아래에 있어요.</div></div>", unsafe_allow_html=True)
    if dd52 <= -RG_BEAR_DD and k_now != "BEAR":
        st.caption("※ 1년 최고점보다 20% 넘게 빠져 있어서, 다른 지표가 좋아 보여도 '상승장'으로는 판정하지 않아요.")

    st.subheader("② 왜 이렇게 판단했나요?")
    for col, (title, icon, word, why) in zip(st.columns(3), rg_groups(b, mk)):
        with col:
            st.markdown(f"**{title}**")
            st.markdown(f"#### {icon} {word}")
            st.caption(why)
    st.caption("세 가지 중 **가격 흐름을 가장 크게(70%)** 보고, 투자 심리와 경제·돈 흐름은 나머지(30%)로 봐요.")

    st.subheader("③ 이 판정, 믿을 만한가요?")
    for line in rg_trust(r, mk):
        st.markdown(line)

    st.subheader("④ 지난 흐름 한눈에 보기")
    w = pd.DataFrame(dict(px=b["px"], st=b["state"])).resample("W-FRI").last().dropna(subset=["px"])
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.84, 0.16], vertical_spacing=0.03)
    fig.add_trace(go.Scatter(x=w.index, y=w["px"], mode="lines", line=dict(color="#90caf9", width=1.4), name=mk.split(" ", 1)[-1]), row=1, col=1)
    for k, (lab, colr) in RG_STATE.items():
        m = w["st"] == k
        fig.add_trace(go.Bar(x=w.index[m], y=[1] * int(m.sum()), marker_color=colr, name=lab, width=7 * 24 * 3600 * 1000), row=2, col=1)
    for e in eps:
        if e["dd"] <= -RG_BEAR_DD:
            fig.add_vrect(x0=e["peak"], x1=e["trough"], fillcolor="rgba(198,40,40,0.10)", line_width=0, row=1, col=1)
    fig.update_yaxes(type="log", row=1, col=1)
    fig.update_yaxes(visible=False, row=2, col=1)
    fig.update_layout(height=460, margin=dict(l=10, r=10, t=10, b=10), barmode="stack", bargap=0,
                      legend=dict(orientation="h", y=-0.12), template="plotly_dark")
    st.plotly_chart(fig, width="stretch")
    st.caption("위 선 = 지수 · 옅은 빨간 칸 = 실제로 20% 넘게 빠졌던 하락장 · 아래 색 띠 = 그 주에 이 화면이 내렸을 판정. "
               "빨간 칸에서 아래 띠가 🔴·🟠으로 바뀌었는지 보면 얼마나 잘 맞았는지 알 수 있어요.")

    st.write("")
    with st.expander("🔬 전문가용 — 지표 8개 · 과거 하락장 전체 기록 · 헛경보 · 통계 · 기준"):
        st.markdown("##### 지표 8개 하나하나")
        last = b["votes"].index[-1]
        rule = dict(RG_RULES)
        rows = [{"지표": ("가격 · " if k in RG_PRICE else "매크로 · ") + k, "판정": _rg_vote_icon(b["votes"].at[last, k]), "지금 값": _rg_now_text(k, b["vals"].at[last, k], mk.endswith("코스피")),
                 "기준": rule.get(k, "")} for k in b["votes"].columns]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(f"종합 점수 = 가격 묶음 평균 × {RG_W_PRICE:.1f} + 매크로 묶음 평균 × {1 - RG_W_PRICE:.1f} (🟢 +1 · ⚪ 0 · 🔴 −1)를 {RG_SMOOTH}일 평균 · "
                   f"{RG_BULL:+.2f} 이상 상승장 · {RG_RISK:+.2f} 이하 하락장 진입 위험 · {RG_BEAR:+.2f} 이하 하락장 · 그 사이 조정·중립 · "
                   + (f"52주 고점 대비 {b['dd52'].iloc[-1] * 100:.1f}%" + (" → −20% 넘게 빠져 있어 상승장 판정 금지 중. " if b['dd52'].iloc[-1] <= -RG_BEAR_DD else ". ") if 'dd52' in b else "")
                   + ("코스피는 미국 데이터를 하루 늦게 반영해요 (코스피 장 마감 때는 그날 미국 종가를 아직 모르므로)." if mk.endswith("코스피") else ""))

        st.markdown("##### 과거 하락장 기록 — 그때 이 판정이 언제 알려 줬나")
        st.caption("검증 순서: 미국(S&P 500 · 나스닥)으로 먼저 확인하고, 코스피는 설계를 바꾸지 않고 한 번만 채점해요. "
                   "단, v2 수정은 코스피 2026년 오판을 보고 나온 것이라 코스피 결과(특히 2026년)는 할인해서 보세요. 1999~2000년 코스피가 더 깨끗한 시험이에요.")
        bears = [e for e in eps if e["dd"] <= -RG_BEAR_DD]
        if not bears:
            st.info("데이터 기간 안에 −20% 넘는 하락장이 없어요.")
        else:
            rows = []
            for e in bears:
                if not e["known"]:
                    rows.append({"하락장": f"{e['peak']:%Y-%m} → {e['trough']:%Y-%m}", "고점 → 바닥": _rg_pct(e["dd"]),
                                 "🔴 하락장 판정": "지표 계산 전 (데이터 부족)", "판정 때 이미 빠진 폭": "-", "판정 뒤 바닥까지 더 빠진 폭": "-",
                                 "🟠 위험 판정": "-", "🟡 회복 (바닥 후)": "-", "🟢 복귀 (바닥 후)": "-", "쓸 수 있던 지표": e["n_ind"]})
                    continue
                fb = (f"{e['fb']:%Y-%m-%d} (고점 +{e['fb_days']}일)" + ("" if e.get("fb_before_trough") else " · 바닥 뒤")) if e["fb"] is not None else "❌ 안 뜸"
                fr = f"고점 +{e['fr_days']}일 ({_rg_pct(e['fr_dd'])})" if e["fr"] is not None else "❌ 안 뜸"
                g = f"+{e['g_days']}일 (바닥 대비 {_rg_pct(e['g_gain'])})" if e.get("g") is not None else ("진행 중" if e["ongoing"] else "아직 없음")
                nv = f"+{e['n_days']}일 ({_rg_pct(e['n_gain'])})" if e.get("n_days") is not None else "-"
                rows.append({"하락장": f"{e['peak']:%Y-%m} → {e['trough']:%Y-%m}" + (" (진행 중)" if e["ongoing"] else ""),
                             "고점 → 바닥": _rg_pct(e["dd"]), "🔴 하락장 판정": fb,
                             "판정 때 이미 빠진 폭": _rg_pct(e.get("fb_dd")), "판정 뒤 바닥까지 더 빠진 폭": _rg_pct(e.get("fb_avoid")),
                             "🟠 위험 판정": fr, "🟡 회복 (바닥 후)": nv, "🟢 복귀 (바닥 후)": g, "쓸 수 있던 지표": e["n_ind"]})
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            ev = [e for e in bears if e["known"] and not e["ongoing"]]
            caught = [e for e in ev if e["fb"] is not None and e.get("fb_before_trough")]
            if ev:
                md = np.median([e["fb_days"] for e in caught]) if caught else None
                mdd = np.median([e["fb_dd"] for e in caught]) if caught else None
                mav = np.median([e["fb_avoid"] for e in caught]) if caught else None
                st.markdown(f"**요약: 끝난 하락장 {len(ev)}번 중 {len(caught)}번을 바닥 전에 🔴로 잡았어요.** "
                            + (f"잡은 경우 고점에서 중간 {md:.0f}일 뒤 · 그때 이미 {mdd * 100:.0f}% 빠진 상태 · "
                               f"그 뒤 바닥까지 {mav * 100:.0f}% 더 빠짐 — 🔴에 팔았다면 피할 수 있었던 폭." if caught else ""))
            st.caption("판정 때 이미 빠진 폭이 크면 '늦게 알려 준' 것이고, 판정 뒤 더 빠진 폭이 크면 '쓸모 있게 알려 준' 것이에요. "
                       "🟡 회복은 🟠/🔴 뒤 바닥을 지나 처음 조정·중립 이상이 된 날, 🟢 복귀는 상승장이 다시 뜬 날 — 바닥보다 한참 늦으면 반등 초반을 놓친다는 뜻이에요.")

        st.markdown("##### 헛경보 기록 — 하락장이 아니었던 조정(−10~−20%)에서 🔴가 떴나")
        corr = [e for e in eps if -RG_BEAR_DD < e["dd"] <= -RG_CORR_DD and e["known"]]
        if corr:
            rows = [{"조정": f"{e['peak']:%Y-%m} → {e['trough']:%Y-%m}" + (" (진행 중)" if e["ongoing"] else ""), "고점 → 바닥": _rg_pct(e["dd"]),
                     "🔴 판정": (f"떴음 (고점 +{e['fb_days']}일)" if e["fb"] is not None else "안 뜸 ✅"),
                     "🔴에 팔고 🟢에 다시 샀다면": (_rg_pct(e.get("whipsaw"), 1) + (" 비싸게 재매수" if (e.get("whipsaw") or 0) > 0 else " 싸게 재매수"))
                     if e.get("whipsaw") is not None else "-"} for e in corr]
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            fa = sum(1 for e in corr if e["fb"] is not None)
            st.markdown(f"**조정 {len(corr)}번 중 {fa}번 🔴 헛경보.** 헛경보가 많으면 하락장을 잘 잡아도 쓸모가 떨어져요.")
        else:
            st.info("판정할 수 있는 조정 구간이 없어요.")

        st.markdown("##### 상태별 이후 6개월 (전체 기간 통계)")
        st.dataframe(r["base"], hide_index=True, width="stretch")
        st.caption("상태가 🔴일 때 '6개월 안에 −20% 넘게 빠질 확률'이 전체 평균보다 뚜렷이 높아야 쓸모 있는 판정이에요. "
                   "평균 수익률이 🔴에서 오히려 높게 나오면, 하락장 판정이 주로 바닥 근처에서 뜬다는 뜻이에요.")

        st.markdown("##### 지표 기준과 한계")
        if True:
            for k, txt in RG_RULES:
                st.markdown(f"- **{k}**: {txt}")
            for txt in RG_OVERRIDES:
                st.markdown(f"- {txt}")
            n_kr = sum(1 for t in RG_KR_SECTORS if t in rg_download(RG_VERSION))
            st.markdown(f"- 국내 업종 ETF: {n_kr}/{len(RG_KR_SECTORS)}개 받음 (3개 이상일 때 시장 폭에 사용)")
            av = r["avail"]
            st.markdown("- **데이터 시작**: " + " · ".join(f"{t} {d:%Y}" for t, d in av.items() if d is not None)
                        + " — 오래된 하락장일수록 쓸 수 있는 지표가 적어요 ('쓸 수 있던 지표' 열).")
            st.markdown("- 이런 지표는 **늦게 반응**해요. 하락장 초입과 바닥을 맞히는 게 아니라 '위험이 높은 구간'을 알려 주는 정도예요.\n"
                        "- 하락장을 −20%로 정의했기 때문에, 판정이 그보다 늦게 뜨는 경우가 많을 수 있어요 (표의 '이미 빠진 폭').\n"
                        "- 국내 변동성 지수(VKOSPI)와 외국인 수급은 안정적으로 받을 수 없어 코스피 20일 변동성 · 원·달러로 대신해요.\n"
                        "- 매수 판정(🟢 1차)에는 전혀 쓰지 않아요. 나중에 '하락장일 때 1회 위험 2% → 1%' 같은 규칙에 쓰려면 백테스트로 먼저 검증해야 해요.")
# <<< REGIME END


# ==========================================
# 🌱 장기 투자 (위성) — 기업 품질 × 가격 매력 종합 판정 (엔진: longterm.py · 판단 보조, 백테스트 검증 아님)
# ==========================================
_LT_SRC = r'''"""
🌱 장기 투자(위성) — 핵심 가격 지표 5개로 점수·등급 판정 (v2: 단순화)

  지표: PER(최근 4분기) · 선행 PER(내년 예상) · PBR · ROE · 배당수익률
  점수: PER·PBR·배당수익률은 '이 종목의 최근 몇 년 중 어디쯤인가'(자기 과거 대비), ROE는 수준, 선행 PER은 이익 증가 기대
  등급: 🟢 매력 높음 · 🟡 보통 · 🟠 매력 낮음 · 🔴 매력 매우 낮음 (적자 기업은 최대 🟠)
  상한(v2.7): 최신 분기 실적 미반영 → 최대 🟡 · 부채비율 과다 → 최대 🟡 · 영업현금흐름 마이너스 → 최대 🟠
             야후 값과 재무제표 계산이 크게 다른 지표 → 그 지표 점수 최대 50점
  정확도: 야후 값과 재무제표로 직접 계산한 값을 대조해 크게 다르면 '확인 필요' 표시

  ※ 판단 보조용. 기준값·가중치는 임의 설정이며 백테스트로 검증된 신호가 아님 → longterm_config.json으로 조정
"""
import copy
import json
import os
from datetime import datetime

import numpy as np
import pandas as pd

VERSION = "v2.8 (2026-12-23) · 바닥 확인에 거래량 흔적 필수 · 돌파 거래량 표시 · 장 마감 후 당일 봉 포함 · 최신 실적 점검 · 업종별 ROE · 부채·현금흐름 점검 · 불일치 지표 상한"
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "longterm_config.json")
WATCH_FILE = os.path.join(HERE, "watchlist.csv")
TICKER_FILE = os.path.join(HERE, "watchlist_tickers.txt")

VERDICT_ORDER = {"🟢": 0, "🟡": 1, "🟠": 2, "🔴": 3, "⚪": 4}
VERDICT_TEXT = {"🟢": "매력 높음 — 분할 매수 검토", "🟡": "보통 — 관찰", "🟠": "매력 낮음 — 대기", "🔴": "매력 매우 낮음 — 회피",
                "⚪": "판정 보류 (자료 부족)"}

DEFAULT_CFG = {
    # 점수 → 등급 (이상)
    "grades": {"🟢": 70, "🟡": 55, "🟠": 40},
    # 지표별 가중치 (자료 없는 지표는 빼고 나머지로 평균)
    "weights": {"per": 30, "pbr": 20, "fper": 15, "roe": 25, "dy": 10},
    "roe": {"bad": 5, "good": 20},               # ROE 5% 이하 0점 → 20% 이상 100점 (기본)
    # 업종별 ROE 기준 [0점, 100점] — 자본을 많이 쓰는 업종은 구조적으로 ROE가 낮아 기준을 낮춤 (임의 설정, 조정 가능)
    "roe_sector": {"Financial Services": [4, 12], "Utilities": [4, 12], "Real Estate": [3, 10],
                   "Energy": [4, 15], "Basic Materials": [4, 15]},
    "roe_industry": {"Auto Manufacturers": [4, 14], "Auto Parts": [4, 14]},
    "fresh_days": 165,                            # 재무 기준일이 이보다 오래되면 '최신 분기 실적 미반영' (분기 91일 + 발표 기한 여유)
    "flag_cap": 50,                               # 야후 값과 재무제표 계산이 크게 다른 지표는 최대 이 점수
    # 재무 안전 점검 (점수에 더하지 않고 '상한'으로만 씀)
    "safety": {"de_max": 200, "de_max_sector": {"Utilities": 350, "Real Estate": 350},
               "de_max_industry": {"Auto Manufacturers": 300}, "skip_sector": ["Financial Services"],
               "accrual_ratio": 1.5},             # 순이익이 영업현금흐름의 1.5배를 넘으면 '현금 뒷받침 약함' 경고
    "fper": {"bad": 1.15, "good": 0.75},         # 선행 PER ÷ PER: 1.15배 이상(이익 감소 예상) 0점 → 0.75배 이하(이익 증가 예상) 100점
    "history_years": 5, "min_months": 18, "report_lag_days": 90,
    "check_tol": 25,                              # 야후 값과 직접 계산 값이 25% 넘게 다르면 '확인 필요'
    "min_metrics": 3,                             # 지표가 3개 미만이면 판정 보류
    "plan": {"tranches": [30, 35, 35], "drop_min": 10, "drop_max": 15, "months": "2~3", "max_weight": 20},
}

LABEL = {"per": "PER (최근 4분기)", "fper": "선행 PER (내년 예상)", "pbr": "PBR", "roe": "ROE", "dy": "배당수익률"}
HOW = {"per": "자기 과거 대비 낮을수록 높은 점수", "pbr": "자기 과거 대비 낮을수록 높은 점수",
       "dy": "자기 과거 대비 높을수록 높은 점수", "roe": "업종별 기준 (기본 5% → 0점 · 20% 이상 → 100점)",
       "fper": "PER보다 낮을수록(이익 증가 예상) 높은 점수"}


def _merge(a, b):
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path=None):
    try:
        with open(path or CONFIG_FILE, encoding="utf-8") as f:
            return _merge(DEFAULT_CFG, json.load(f))
    except Exception:
        return copy.deepcopy(DEFAULT_CFG)


def lin(x, bad, good):
    if x is None or not np.isfinite(x):
        return np.nan
    if good == bad:
        return 100.0 if x >= good else 0.0
    return float(np.clip((x - bad) / (good - bad), 0, 1) * 100)


def _num(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except Exception:
        return None


# ───────────────────────── 데이터 ─────────────────────────
def fetch(ticker, yf=None):
    if yf is None:
        import yfinance as yf
    t = yf.Ticker(ticker)
    raw = {"ticker": ticker, "fetched": datetime.now().strftime("%Y-%m-%d %H:%M"), "errors": []}
    for k in ("info", "income_stmt", "quarterly_income_stmt", "balance_sheet", "quarterly_balance_sheet", "calendar",
              "cashflow", "quarterly_cashflow"):
        try:
            raw[k] = getattr(t, k)
        except Exception as e:
            raw[k] = None
            raw["errors"].append(f"{k}: {type(e).__name__}")
    try:                                   # 배당 반영 안 한 종가 (PER·PBR·배당수익률 과거값은 실제 당시 주가로 계산해야 함)
        h = t.history(period="6y", auto_adjust=False)
        o = h[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        if getattr(o.index, "tz", None) is not None:
            o.index = o.index.tz_localize(None)
        raw["ohlcv"] = o
        s = h["Close"].dropna()
        if getattr(s.index, "tz", None) is not None:
            s.index = s.index.tz_localize(None)
        raw["close"] = s
    except Exception as e:
        raw["close"] = None
        raw["errors"].append(f"history: {type(e).__name__}")
    try:
        d = t.dividends
        if getattr(d.index, "tz", None) is not None:
            d.index = d.index.tz_localize(None)
        raw["dividends"] = d
    except Exception:
        raw["dividends"] = None
    return raw


def _row(df, names):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.Series(dtype=float)
    for n in names:
        if n in df.index:
            s = pd.to_numeric(df.loc[n], errors="coerce")
            if isinstance(s, pd.DataFrame):
                s = s.iloc[0]
            s.index = pd.to_datetime(s.index)
            s = s.dropna().sort_index()
            if len(s):
                return s
    return pd.Series(dtype=float)


NI = ["Net Income Common Stockholders", "Net Income", "Net Income From Continuing Operation Net Minority Interest"]
EQUITY = ["Common Stock Equity", "Stockholders Equity"]


def _ttm_ni(raw):
    q = _row(raw.get("quarterly_income_stmt"), NI)
    if len(q) >= 4 and (q.index[-1] - q.index[-4]).days < 400:
        return float(q.iloc[-4:].sum()), q.index[-1], "최근 4분기"
    a = _row(raw.get("income_stmt"), NI)
    return (float(a.iloc[-1]), a.index[-1], "최근 연간") if len(a) else (None, None, None)


OCF = ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"]
CAPEX = ["Capital Expenditure"]
FCF = ["Free Cash Flow"]
DEBT = ["Total Debt"]


def _ttm(raw, qkey, akey, names):
    """분기 4개 합(최근 4분기), 없으면 최근 연간 → (값, 기준일, 종류)"""
    q = _row(raw.get(qkey), names)
    if len(q) >= 4 and (q.index[-1] - q.index[-4]).days < 400:
        return float(q.iloc[-4:].sum()), q.index[-1], "최근 4분기"
    a = _row(raw.get(akey), names)
    return (float(a.iloc[-1]), a.index[-1], "최근 연간") if len(a) else (None, None, None)


def roe_band(info, cfg):
    """업종별 ROE 기준 (0점, 100점, 설명)"""
    sec, ind = (info or {}).get("sector") or "", (info or {}).get("industry") or ""
    for k, v in (cfg.get("roe_industry") or {}).items():
        if k and k in ind:
            return float(v[0]), float(v[1]), ind
    v = (cfg.get("roe_sector") or {}).get(sec)
    if v:
        return float(v[0]), float(v[1]), sec
    return float(cfg["roe"]["bad"]), float(cfg["roe"]["good"]), None


def _equity_now(raw):
    for src in ("quarterly_balance_sheet", "balance_sheet"):
        s = _row(raw.get(src), EQUITY)
        if len(s):
            return float(s.iloc[-1]), s.index[-1]
    return None, None


def _monthly(close):
    try:
        return close.resample("ME").last().dropna()
    except Exception:                       # pandas 2.2 미만
        return close.resample("M").last().dropna()


def _hist_ratio(close, ann, now_val, now_ps, lag, years):
    """과거 배수: 월말 주가 ÷ (현재 주당값 × 그때 알 수 있던 연간값 / 현재값). 단위·우선주 문제를 피하려고 '현재 주당값'에 비율로 맞춤"""
    if close is None or not len(close) or not len(ann) or not now_val or now_ps is None or now_ps <= 0:
        return None
    avail = pd.Series(ann.values, index=ann.index + lag)
    mo = _monthly(close)
    mo = mo[mo.index >= max(avail.index[0], mo.index[-1] - pd.DateOffset(years=years))]
    if not len(mo):
        return None
    per_share = (avail / now_val * now_ps).reindex(avail.index.union(mo.index)).ffill().reindex(mo.index)
    out = (mo / per_share)[per_share > 0].dropna()
    return out if len(out) else None


def _pct(hist, cur):
    return float((hist < cur).mean() * 100)


# ───────────────────────── 지표 계산 ─────────────────────────
def compute(raw, cfg):
    """모든 값은 '전일 종가' 기준. 야후 PER·PBR·선행 PER은 현재가 기준이라 (전일 종가 ÷ 현재가) 비율로 맞춤"""
    info = raw.get("info") or {}
    close_all = raw.get("close")
    live = _num(info.get("currentPrice") or info.get("regularMarketPrice"))
    if close_all is not None and len(close_all):
        live = live or float(close_all.iloc[-1])
        close = _drop_today(close_all, raw.get("ticker"))
        close = close if len(close) else close_all
    else:
        close = close_all
    price = float(close.iloc[-1]) if close is not None and len(close) else live
    adj = (price / live) if (price and live) else 1.0          # 야후 '현재가 기준' 비율 → 전일 종가 기준
    if not (0.5 < adj < 2.0):
        adj = 1.0
    shares = _num(info.get("sharesOutstanding"))
    lag = pd.Timedelta(days=cfg["report_lag_days"])
    yrs = cfg["history_years"]
    tol = cfg["check_tol"] / 100
    ni, ni_dt, ni_kind = _ttm_ni(raw)
    eq, eq_dt = _equity_now(raw)
    M, flags, notes, compared = {}, {}, [], []

    def check(k, yahoo, mine, what):
        if yahoo is not None and mine is not None and mine > 0 and yahoo > 0:
            compared.append(k)
        if yahoo is not None and mine is not None and mine > 0 and yahoo > 0 and abs(yahoo / mine - 1) > tol:
            flags[k] = f"야후 {yahoo:.2f} vs 재무제표 계산 {mine:.2f} ({what}) — 차이 {abs(yahoo / mine - 1) * 100:.0f}%, 공시로 확인 필요"

    mcap = price * shares if (price and shares) else None
    # PER
    pe_y = _num(info.get("trailingPE"))
    pe_y = pe_y * adj if pe_y is not None else None
    eps_y = _num(info.get("trailingEps"))
    if pe_y is None and eps_y and eps_y > 0 and price:
        pe_y = price / eps_y
    pe_m = mcap / ni if (mcap and ni and ni > 0) else None
    loss = (ni is not None and ni <= 0) or (eps_y is not None and eps_y <= 0)
    if loss:
        M["per"] = dict(v=None, why="적자 (이익이 마이너스라 PER 의미 없음)")
    elif pe_y or pe_m:
        pe = pe_y if pe_y else pe_m
        if not pe_y:
            notes.append("PER: 야후 값이 없어 재무제표(시가총액 ÷ 순이익)로 계산")
        check("per", pe_y, pe_m, "시가총액 ÷ " + (ni_kind or "순이익"))
        hist = _hist_ratio(close, _row(raw.get("income_stmt"), NI), ni, price / pe if pe else None, lag, yrs) if ni and ni > 0 else None
        M["per"] = dict(v=pe, hist=hist)
    # 선행 PER
    fpe = _num(info.get("forwardPE"))
    fpe = fpe * adj if fpe is not None else None
    if fpe is not None and 0 < fpe < 500 and M.get("per", {}).get("v"):
        M["fper"] = dict(v=fpe, ratio=fpe / M["per"]["v"])
    elif fpe is not None and 0 < fpe < 500:
        M["fper"] = dict(v=fpe, ratio=None, why="현재 PER이 없어 비교 불가")
    # PBR
    pb_y = _num(info.get("priceToBook"))
    pb_y = pb_y * adj if pb_y is not None else None
    pb_m = mcap / eq if (mcap and eq and eq > 0) else None
    if pb_y or pb_m:
        pb = pb_y if pb_y else pb_m
        if not pb_y:
            notes.append("PBR: 야후 값이 없어 재무제표(시가총액 ÷ 자본총계)로 계산")
        check("pbr", pb_y, pb_m, "시가총액 ÷ 자본총계")
        hist = _hist_ratio(close, _row(raw.get("balance_sheet"), EQUITY), eq, price / pb if pb else None, lag, yrs) if eq else None
        M["pbr"] = dict(v=pb, hist=hist)
    elif eq is not None and eq <= 0:
        M["pbr"] = dict(v=None, why="자본잠식 (자본총계 마이너스)")
    # ROE
    roe_y = _num(info.get("returnOnEquity"))
    roe_y = roe_y * 100 if roe_y is not None else None
    roe_m = ni / eq * 100 if (ni is not None and eq and eq > 0) else None
    if roe_y is not None or roe_m is not None:
        roe = roe_y if roe_y is not None else roe_m
        if roe_y is not None and roe_m is not None:
            compared.append("roe")
        if roe_y is not None and roe_m is not None and abs(roe_y - roe_m) > max(3, abs(roe_m) * tol):
            flags["roe"] = f"야후 {roe_y:.1f}% vs 재무제표 계산 {roe_m:.1f}% — 공시로 확인 필요"
        M["roe"] = dict(v=roe)
    # 배당수익률 (최근 12개월 배당 ÷ 주가, 배당 반영 안 한 실제 주가 기준)
    dv = raw.get("dividends")
    if dv is not None and len(dv) and price and close is not None and len(close):
        last12 = float(dv[(dv.index > close.index[-1] - pd.DateOffset(years=1)) & (dv.index <= close.index[-1])].sum())
        dy = last12 / price * 100
        mo = _monthly(close)
        mo = mo[mo.index >= mo.index[-1] - pd.DateOffset(years=yrs)]
        dsum = dv.rolling("365D").sum()
        d_at = dsum.reindex(dsum.index.union(mo.index)).ffill().reindex(mo.index).fillna(0)
        start_ok = mo.index >= dv.index[0] + pd.DateOffset(years=1)
        hist = (d_at / mo * 100)[start_ok]
        y_dy = _num(info.get("trailingAnnualDividendYield"))
        if y_dy is not None and dy > 0:
            compared.append("dy")
        if y_dy is not None and dy > 0 and abs(y_dy * 100 / dy - 1) > tol:
            flags["dy"] = f"야후 {y_dy * 100:.2f}% vs 배당 내역 계산 {dy:.2f}% — 특별배당·통화 확인 필요"
        M["dy"] = dict(v=dy, hist=hist if len(hist) else None)
    elif price:
        M["dy"] = dict(v=0.0, hist=None, why="최근 5년 배당 없음")
    # 재무 안전 점검: 영업현금흐름 · 잉여현금흐름 · 부채비율 · 이익의 현금 뒷받침
    ocf, ocf_dt, ocf_kind = _ttm(raw, "quarterly_cashflow", "cashflow", OCF)
    fcf, _fd, _fk = _ttm(raw, "quarterly_cashflow", "cashflow", FCF)
    if fcf is None and ocf is not None:
        cx, _cd, _ck = _ttm(raw, "quarterly_cashflow", "cashflow", CAPEX)
        fcf = ocf + cx if cx is not None else None          # 야후 설비투자는 음수
    debt = None
    for src in ("quarterly_balance_sheet", "balance_sheet"):
        d_ = _row(raw.get(src), DEBT)
        if len(d_):
            debt = float(d_.iloc[-1])
            break
    de = debt / eq * 100 if (debt is not None and eq and eq > 0) else None
    if de is None:
        de_y = _num(info.get("debtToEquity"))            # 야후는 % 단위
        de = de_y if de_y is not None and de_y >= 0 else None
    safety = dict(ocf=ocf, ocf_kind=ocf_kind, fcf=fcf, debt=debt, de=de, ni=ni,
                  accrual=(ni / ocf if (ni and ocf and ni > 0 and ocf > 0) else None))
    return dict(M=M, flags=flags, notes=notes, info=info, price=price, close=close, loss=loss, live=live,
                fin_date=ni_dt or eq_dt, fin_kind=ni_kind, compared=compared, safety=safety)


def _scores(c, cfg, price=None):
    """지표별 점수. price를 넣으면 '그 주가라면' 점수 (판정이 바뀌는 가격 역산용)"""
    p0 = c["price"]
    f = (price / p0) if (price and p0) else 1.0
    out = {}
    mn = cfg["min_months"]
    for k in ("per", "pbr"):
        d = c["M"].get(k)
        if d and d.get("v") and d.get("hist") is not None and len(d["hist"]) >= mn:
            cur = d["v"] * f
            out[k] = dict(v=cur, s=100 - _pct(d["hist"], cur), pct=_pct(d["hist"], cur))
    d = c["M"].get("dy")
    if d and d.get("v") and d.get("hist") is not None and len(d["hist"]) >= mn:
        cur = d["v"] / f
        out["dy"] = dict(v=cur, s=_pct(d["hist"], cur), pct=_pct(d["hist"], cur))
    d = c["M"].get("roe")
    if d and d.get("v") is not None:
        bad, good, _src = roe_band(c.get("info"), cfg)
        out["roe"] = dict(v=d["v"], s=lin(d["v"], bad, good))
    d = c["M"].get("fper")
    if d and d.get("ratio"):
        out["fper"] = dict(v=d["v"] * f, s=lin(d["ratio"], cfg["fper"]["bad"], cfg["fper"]["good"]), ratio=d["ratio"])
    cap = cfg.get("flag_cap")
    if cap is not None:
        for k in (c.get("flags") or {}):
            if k in out and np.isfinite(out[k]["s"]) and out[k]["s"] > cap:
                out[k]["s"], out[k]["capped"] = float(cap), True
    return out


REASON_DOWN = {"per": "PER이 자기 과거보다 높음", "pbr": "PBR이 자기 과거보다 높음", "fper": "이익 증가 전망 약함",
               "roe": "수익성(ROE) 낮음", "dy": "배당수익률이 과거보다 낮음"}
REASON_UP = {"per": "PER이 자기 과거보다 낮음", "pbr": "PBR이 자기 과거보다 낮음", "fper": "이익 증가 전망",
             "roe": "수익성(ROE) 높음", "dy": "배당수익률이 과거보다 높음"}


def _reasons(sc, cfg):
    """점수를 가장 많이 깎은 항목 / 가장 많이 올린 항목 (가중치 반영)"""
    W = cfg["weights"]
    den = sum(W[k] for k in sc if k in W and np.isfinite(sc[k]["s"])) or 1
    down = sorted([((100 - sc[k]["s"]) * W[k] / den, k) for k in sc if k in W and np.isfinite(sc[k]["s"]) and sc[k]["s"] < 50], reverse=True)
    up = sorted([(sc[k]["s"] * W[k] / den, k) for k in sc if k in W and np.isfinite(sc[k]["s"]) and sc[k]["s"] >= 60], reverse=True)
    return [f"{REASON_DOWN[k]} ({sc[k]['s']:.0f}점)" for _, k in down[:2]], [f"{REASON_UP[k]} ({sc[k]['s']:.0f}점)" for _, k in up[:2]]


def safety_caps(c, cfg, today=None):
    """점수와 별개로 등급 상한을 거는 조건들 → [(최대 등급, 이유)]"""
    out = []
    S = cfg.get("safety") or {}
    info = c.get("info") or {}
    sec, ind = info.get("sector") or "", info.get("industry") or ""
    today = pd.Timestamp(today or pd.Timestamp.today()).normalize()
    fd = c.get("fin_date")
    if fd is not None and (today - pd.Timestamp(fd)).days > cfg.get("fresh_days", 165):
        out.append(("🟡", f"최신 분기 실적 미반영 — 재무 기준 {pd.Timestamp(fd):%Y-%m-%d}, 그다음 분기 실적이 이미 나왔을 시기예요 (야후 갱신 지연)"))
    sf = c.get("safety") or {}
    if sec not in (S.get("skip_sector") or []):
        if sf.get("ocf") is not None and sf["ocf"] < 0:
            out.append(("🟠", f"영업활동 현금흐름 마이너스 ({sf.get('ocf_kind') or ''}) — 장사로 현금을 못 벌고 있어요"))
        lim = next((v for k, v in (S.get("de_max_industry") or {}).items() if k and k in ind), None) \
            or (S.get("de_max_sector") or {}).get(sec) or S.get("de_max")
        if lim and sf.get("de") is not None and sf["de"] > lim:
            out.append(("🟡", f"부채비율 {sf['de']:.0f}% — 이 업종 기준 {lim:.0f}% 초과"))
    return out


def _total(sc, cfg):
    W = cfg["weights"]
    num = sum(sc[k]["s"] * W[k] for k in sc if k in W and np.isfinite(sc[k]["s"]))
    den = sum(W[k] for k in sc if k in W and np.isfinite(sc[k]["s"]))
    return (num / den if den else np.nan), sum(1 for k in sc if k in W and np.isfinite(sc[k]["s"]))


def _grade(score, n, loss, cfg):
    if n < cfg["min_metrics"] or not np.isfinite(score):
        return "⚪"
    G = cfg["grades"]
    v = "🟢" if score >= G["🟢"] else "🟡" if score >= G["🟡"] else "🟠" if score >= G["🟠"] else "🔴"
    if loss and v in ("🟢", "🟡"):
        v = "🟠"
    return v


def evaluate(raw, inputs=None, cfg=None, **_):
    cfg = cfg or load_config()
    c = compute(raw, cfg)
    sc = _scores(c, cfg)
    score, n = _total(sc, cfg)
    score = float(round(score)) if np.isfinite(score) else score     # 화면 점수와 등급 기준을 같은 정수로
    verdict = _grade(score, n, c["loss"], cfg)
    caps = safety_caps(c, cfg) if verdict != "⚪" else []
    for mx, _why in caps:
        if VERDICT_ORDER[verdict] < VERDICT_ORDER[mx]:
            verdict = mx
    vtext = VERDICT_TEXT[verdict]
    r_down, r_up = _reasons(sc, cfg)
    bad_, good_, band_src = roe_band(c.get("info"), cfg)
    if verdict == "⚪" and c["loss"]:
        vtext = "판정 보류 (적자라 PER 등 판단 지표가 부족)"
    cur = c["info"].get("currency") or ""
    # 표에 쓸 줄 (점수 없는 지표도 값은 보여 줌)
    rows = []
    for k in ("per", "fper", "pbr", "roe", "dy"):
        d, s = c["M"].get(k, {}), sc.get(k)
        h = d.get("hist") if isinstance(d, dict) else None
        dec = 2 if (h is not None and len(h) and float(h.max()) < 3) else 1
        rng = f"{float(h.min()):.{dec}f} ~ {float(h.max()):.{dec}f}" + ("%" if k == "dy" else "배") if (h is not None and len(h)) else "-"
        if k in ("per", "pbr"):
            where = (f"하위 {s['pct']:.0f}% → {'과거보다 싼 편' if s['pct'] < 35 else '과거보다 비싼 편' if s['pct'] > 65 else '과거 평균 근처'}" if s else "-")
        elif k == "dy":
            where = (f"하위 {s['pct']:.0f}% → {'배당이 과거보다 높음 = 싼 편' if s['pct'] > 65 else '배당이 과거보다 낮음 = 비싼 편' if s['pct'] < 35 else '과거 평균 근처'}" if s else "-")
        elif k == "fper":
            where = (f"PER의 {s['ratio']:.2f}배 ({'이익 증가 예상' if s['ratio'] < 0.95 else '이익 감소 예상' if s['ratio'] > 1.05 else '이익 비슷'})" if s else "-")
        else:
            rv = d.get("v") if isinstance(d, dict) else None
            where = (("높음" if rv >= good_ else "보통" if rv >= (bad_ + good_) / 2 else "낮음")
                     + f" ({'업종 기준' if band_src else '기준'} {bad_:g}→{good_:g}%)") if rv is not None else "-"
        v = d.get("v") if isinstance(d, dict) else None
        val = "-" if v is None else (f"{v:.1f}%" if k in ("roe", "dy") else f"{v:.2f}배" if v < 3 else f"{v:.1f}배")
        rows.append(dict(key=k, 지표=LABEL[k], 값=val + (" ⚠️" if k in c["flags"] else ""), 과거범위=rng, 위치=where,
                         점수=(f"{round(s['s'])} (상한)" if s.get("capped") else round(s["s"])) if s and np.isfinite(s["s"]) else "-",
                         가중치=cfg["weights"].get(k, 0),
                         why=(d.get("why") if isinstance(d, dict) and d else "자료 없음")))
    # 판정이 바뀌는 가격 (🟢 기준 점수가 되는 주가)
    green = cfg["grades"]["🟢"]
    p_green, cond = None, []
    p0 = c["price"]
    if verdict != "⚪" and p0:
        f = lambda p: _total(_scores(c, cfg, p), cfg)[0]  # noqa: E731
        lo, hi = p0 * 0.5, p0 * 1.5
        if np.isfinite(f(lo)) and np.isfinite(f(hi)):
            if f(hi) >= green:
                cond.append("현재가보다 50% 올라도 🟢 점수 유지")
            elif f(lo) < green:
                cond.append("현재가보다 50% 떨어져도 🟢 점수에 못 미침 (ROE·이익 전망처럼 가격과 무관한 항목이 낮음)")
            else:
                for _ in range(50):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if f(mid) >= green else (lo, mid)
                p_green = lo
                cond.append(f"주가 {fmt_px(p_green, cur)} 이하면 🟢 ({(p_green / p0 - 1) * 100:+.0f}%)" if verdict != "🟢"
                            else f"주가가 {fmt_px(p_green, cur)} 위로 오르면 🟢에서 내려감 ({(p_green / p0 - 1) * 100:+.0f}%)")
        if c["loss"]:
            cond.append("적자 기업이라 최대 🟠 — 흑자 전환 전에는 PER로 판단할 수 없음")
        if caps:
            cond = [("(점수 기준) " + x) if x.startswith("주가") else x for x in cond]
            cond.append("아래 '등급 상한' 조건이 풀리기 전에는 점수가 높아도 " + caps[0][0] + "보다 위로 올라가지 않음")
    # 다음 점검
    nxt, nxt_src = None, None
    cal = raw.get("calendar")
    try:
        ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
        ed = [pd.Timestamp(x) for x in (ed if isinstance(ed, (list, tuple)) else [ed]) if x is not None]
        fut = [x for x in ed if x.normalize() >= pd.Timestamp.today().normalize() - pd.Timedelta(days=1)]
        if fut:
            nxt, nxt_src = min(fut), "다음 실적 발표일"
    except Exception:
        pass
    if nxt is None and c["fin_date"] is not None:
        nxt = pd.Timestamp(c["fin_date"]) + pd.Timedelta(days=135)
        while nxt < pd.Timestamp.today():
            nxt += pd.Timedelta(days=91)
        nxt_src = "추정 (최근 분기 + 약 4.5개월)"
    hy = [len(d["hist"]) for k, d in c["M"].items() if k in ("per", "pbr") and isinstance(d, dict) and d.get("hist") is not None]
    return dict(ticker=raw.get("ticker"), name=c["info"].get("shortName") or c["info"].get("longName") or raw.get("ticker"),
                verdict=verdict, verdict_text=vtext, score=score, n=n, rows=rows, flags=c["flags"],
                notes=c["notes"] + [f"조회 실패: {e}" for e in raw.get("errors", [])], loss=c["loss"], cond=cond, p_green=p_green,
                price=p0, currency=cur, fin_date=c["fin_date"], fin_kind=c["fin_kind"], hist_years=(max(hy) / 12 if hy else 0),
                price_date=(c["close"].index[-1] if c["close"] is not None and len(c["close"]) else None),
                fetched=raw.get("fetched"), next_check=nxt, next_src=nxt_src, cfg=cfg,
                caps=caps, safety=c.get("safety") or {}, compared=c.get("compared") or [], reasons_down=r_down, reasons_up=r_up,
                roe_band=(bad_, good_, band_src), sector=c["info"].get("sector"), industry=c["info"].get("industry"))


def fmt_px(p, cur):
    if p is None:
        return "-"
    if cur == "KRW":
        return f"₩{p:,.0f}"
    return f"{'$' if cur in ('USD', '') else cur + ' '}{p:,.2f}"


def plan(res, sat_equity, max_weight=None, cfg=None):
    cfg = cfg or res["cfg"]
    P = cfg["plan"]
    mw = max_weight if max_weight is not None else P["max_weight"]
    cap = sat_equity * mw / 100
    p = res["price"]
    rows, px = [], p
    for i, pct in enumerate(P["tranches"]):
        amt = cap * pct / 100
        if i == 0:
            when = "지금 (1차)"
        else:
            lo, hi = px * (1 - P["drop_max"] / 100), px * (1 - P["drop_min"] / 100)
            when = f"{P['months']}개월 뒤 또는 {i}차 가격 대비 −{P['drop_min']}~{P['drop_max']}% ({fmt_px(lo, res['currency'])}~{fmt_px(hi, res['currency'])})"
            px = (lo + hi) / 2
        rows.append(dict(차수=f"{i + 1}차", 비중=f"{pct}%", 금액=amt, 조건=when))
    return dict(cap=cap, max_weight=mw, rows=rows)


# ───────────────────────── watchlist.csv ─────────────────────────
WATCH_COLS = ["date", "ticker", "name", "verdict", "score", "per", "fper", "pbr", "roe", "dy", "price", "currency", "price_for_green"]


def to_row(res, inputs=None, date=None):
    r = lambda x, n=1: (round(float(x), n) if x is not None and np.isfinite(x) else None)  # noqa: E731
    val = {x["key"]: x["값"].replace(" ⚠️", "").rstrip("배%") for x in res["rows"]}
    num = lambda k: _num(val.get(k)) if val.get(k) not in (None, "-") else None  # noqa: E731
    return dict(date=date or datetime.now().strftime("%Y-%m-%d"), ticker=res["ticker"], name=res["name"], verdict=res["verdict"],
                score=r(res["score"]), per=num("per"), fper=num("fper"), pbr=num("pbr"), roe=num("roe"), dy=num("dy"),
                price=r(res["price"], 4), currency=res["currency"], price_for_green=r(res["p_green"], 4))


def read_watch(path=None):
    try:
        d = pd.read_csv(path or WATCH_FILE, encoding="utf-8-sig", dtype={"ticker": str})
        if "score" not in d.columns:            # v1 기록(품질·가격 점수)은 형식이 달라 읽지 않음
            return pd.DataFrame(columns=WATCH_COLS)
        return d[[c for c in WATCH_COLS if c in d.columns]]
    except Exception:
        return pd.DataFrame(columns=WATCH_COLS)


def upsert(df, row):
    df = df[~((df["date"].astype(str) == row["date"]) & (df["ticker"].astype(str) == row["ticker"]))] if len(df) else df
    return pd.concat([df, pd.DataFrame([row])], ignore_index=True)[WATCH_COLS].sort_values(["date", "ticker"]).reset_index(drop=True)


def latest_table(df):
    if df is None or not len(df):
        return pd.DataFrame()
    df = df.sort_values("date")
    out = []
    for tk, g in df.groupby("ticker"):
        last = g.iloc[-1]
        prev = g[g["verdict"] != last["verdict"]]
        chg = f"{prev.iloc[-1]['verdict']} → {last['verdict']} ({last['date']})" if len(g) > 1 and g.iloc[-2]["verdict"] != last["verdict"] else ""
        since = g[g["date"] > prev.iloc[-1]["date"]].iloc[0]["date"] if len(prev) else g.iloc[0]["date"]
        f = lambda x, u="": "-" if pd.isna(x) else f"{x:.1f}{u}"  # noqa: E731
        out.append({"등급": last["verdict"], "종목": f"{last['name']} ({tk})", "점수": last["score"], "PER": f(last["per"]), "선행 PER": f(last["fper"]),
                    "PBR": f(last["pbr"]), "ROE": f(last["roe"], "%"), "배당": f(last["dy"], "%"), "주가": fmt_px(last["price"], last["currency"]),
                    "🟢 주가": fmt_px(last["price_for_green"], last["currency"]) if pd.notna(last["price_for_green"]) else "-",
                    "변화": chg or f"{last['verdict']} 유지 ({since}부터)", "기준일": last["date"],
                    "_o": VERDICT_ORDER.get(last["verdict"], 9), "_s": -(last["score"] if pd.notna(last["score"]) else -1)})
    return pd.DataFrame(out).sort_values(["_o", "_s"]).drop(columns=["_o", "_s"]).reset_index(drop=True)


def read_tickers(path=None):
    out = []
    try:
        for line in open(path or TICKER_FILE, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if line:
                out.append((line.split()[0].upper(), None))
    except Exception:
        pass
    return out


def last_inputs(df, ticker):
    return {}


# ═════════════════════════ 차트 바닥 분석 (스마트 머니 흔적) ═════════════════════════
#   일봉·주봉·월봉에서 '큰 하락 → 투매 → 매도 고갈 → 매집 → 바닥 다지기 → 추세 전환' 흔적을 찾아 ✅/❌로 보여 주고,
#   바닥 박스 기준으로 1·2·3차 분할 매수 가격대와 '바닥 실패 경고' 가격을 계산
#   ※ 백테스트로 검증한 규칙이 아님. 차트를 대신 읽어 주는 체크리스트
TF = {
    "M": dict(name="월봉", rule="ME", look=36, vavg=12, k=2, base_min=3, dd_min=25, ma=10, box_cap=45),
    "W": dict(name="주봉", rule="W-FRI", look=52, vavg=20, k=3, base_min=5, dd_min=20, ma=10, box_cap=35),
    "D": dict(name="일봉", rule=None, look=120, vavg=50, k=5, base_min=15, dd_min=15, ma=20, box_cap=25),
}
STAGE = {-1: "➖ 큰 하락 없음", 0: "🔻 하락 중", 1: "⏳ 바닥 형성 중", 2: "✅ 바닥 확인", 3: "↗️ 바닥 후 크게 반등"}
VOL_CHECKS = ("climax", "exhaust", "accum")     # 거래량으로 보는 흔적 — 바닥 확인에는 이 중 1개 이상 필요
BREAK_VOL = 1.3                                 # 돌파한 봉의 거래량이 그 전 평균의 이 배수 이상이면 "거래량 동반" (참고 표시 · 검증한 값 아님)
CHECK_LABEL = {"climax": "투매 흔적", "exhaust": "매도 고갈", "accum": "매집 흔적", "base": "바닥 다지기",
               "spring": "속임수 하락 후 회복", "trend": "추세 전환", "candle": "반등 캔들"}
CHECK_HOW = {"climax": "바닥 근처에 평균 2배 넘는 거래량의 큰 음봉이나 긴 아래꼬리",
             "exhaust": "바닥 뒤 하락하는 날 거래량이 바닥 전보다 20% 넘게 줄어듦",
             "accum": "가격은 저점을 다시 찍는데 OBV(거래량 누적)는 저점이 높아짐, 또는 바닥 뒤 상승일 거래량이 하락일의 1.2배 이상",
             "base": "바닥을 다시 깨지 않고 일정 기간 박스권 유지",
             "spring": "직전 저점을 잠깐 깼다가 곧바로 다시 올라옴 (개미 손절 유도 후 매집)",
             "trend": "하락 추세선 돌파, 또는 이동평균 위로 올라오고 이동평균이 상승 전환 (돌파 거래량은 근거 상세에 참고 표시)",
             "candle": "바닥 박스 아래쪽에서 망치형·상승 장악형 캔들"}


def _resample(df, rule):
    if rule is None:
        return df.copy()
    try:
        r = df.resample(rule)
    except Exception:
        r = df.resample("M" if rule == "ME" else rule)
    out = pd.DataFrame({"Open": r["Open"].first(), "High": r["High"].max(), "Low": r["Low"].min(),
                        "Close": r["Close"].last(), "Volume": r["Volume"].sum()}).dropna(subset=["Close"])
    return out


def _atr(df, n=14):
    pc = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=max(3, n // 2)).mean()


def _pivots(x, k, kind):
    v = x.to_numpy()
    out = []
    for i in range(k, len(v) - k):
        seg = v[i - k:i + k + 1]
        if (kind == "low" and v[i] == seg.min()) or (kind == "high" and v[i] == seg.max()):
            out.append(i)
    return out


def analyze_tf(daily, key, crypto=False, today=None):
    """daily: 일봉 OHLCV · key: M/W/D · crypto: 코인은 변동성이 커서 '큰 하락'·'박스 높이' 기준을 넓힘
    today: 거래소 현지 오늘 날짜 — 주봉·월봉은 기간이 끝나지 않은 마지막 봉(미완성)을 빼고 봄"""
    p = dict(TF[key])
    if crypto:
        p["dd_min"], p["box_cap"] = p["dd_min"] * 1.5, p["box_cap"] * 1.6
    df = _resample(daily, p["rule"])
    partial = False
    if p["rule"] and len(df):
        td = pd.Timestamp(today or pd.Timestamp.today()).normalize()
        if df.index[-1].normalize() >= td:                # 이번 주(금요일)·이번 달(말일)이 아직 안 끝남
            df, partial = df.iloc[:-1], True
    if len(df) < max(30, p["look"] // 2):
        return dict(key=key, name=p["name"], ok=False, why=f"{p['name']} 자료 부족 ({len(df)}개)")
    n = len(df)
    atr = _atr(df)
    vavg = df["Volume"].rolling(p["vavg"], min_periods=max(5, p["vavg"] // 2)).mean().shift(1)
    W = df.iloc[-p["look"]:]
    # 최근 하락 = 기간 안 최고점 → 그 뒤 최저점 (최고점보다 앞선 옛 저점은 보지 않음)
    pk = df.index.get_loc(W["High"].idxmax())
    peak = float(df["High"].iloc[pk])
    t = df.index.get_loc(df.iloc[pk:]["Low"].idxmin())
    trough = float(df["Low"].iloc[t])
    dd = trough / peak - 1 if peak > 0 else 0
    after = df.iloc[t + 1:]
    na = len(after)
    close = float(df["Close"].iloc[-1])
    box_high = float(after["High"].max()) if na else float(df["High"].iloc[t])
    a_now = float(atr.iloc[-1]) if np.isfinite(atr.iloc[-1]) else (box_high - trough) / 3
    C, D, marks = {}, {}, {"peak": df.index[pk], "trough": df.index[t]}
    vol_ok = df["Volume"].iloc[-p["look"]:].sum() > 0

    # 1) 투매: 바닥 앞뒤(이 차트 기준 2k봉) 기간의 '일봉'에서 평균 2배 거래량 + (큰 음봉 또는 긴 아래꼬리)
    #    주봉·월봉은 하루짜리 투매가 합쳐지면서 묻히므로 항상 일봉으로 찾음
    dd_ = daily
    d_atr = _atr(dd_)
    d_vavg = dd_["Volume"].rolling(50, min_periods=20).mean().shift(1)
    lo_d = df.index[max(0, t - 2 * p["k"])] - (pd.Timedelta(days=0) if key == "D" else pd.Timedelta(days=31 if key == "M" else 7))
    hi_d = df.index[min(n - 1, t + 2 * p["k"])]
    best = None
    for dt in dd_.index[(dd_.index >= lo_d) & (dd_.index <= hi_d)]:
        i = dd_.index.get_loc(dt)
        va = d_vavg.iloc[i]
        if not (np.isfinite(va) and va > 0):
            continue
        o, h, l, c, v = (float(dd_[x].iloc[i]) for x in ("Open", "High", "Low", "Close", "Volume"))
        rng, a = h - l, float(d_atr.iloc[i]) if np.isfinite(d_atr.iloc[i]) else h - l
        big_down = c < o and rng >= 1.5 * a and (c - l) <= 0.5 * rng
        wick = rng > 0 and (min(o, c) - l) >= 0.5 * rng
        if v / va >= 2 and (big_down or wick) and (best is None or v / va > best[0]):
            best = (v / va, dt, "큰 음봉" if big_down else "긴 아래꼬리")
    C["climax"] = best is not None
    if best:
        D["climax"] = f"{best[1]:%Y-%m-%d} {best[2]} · 거래량 평균의 {best[0]:.1f}배 (일봉 기준)"
        marks["climax"] = best[1]

    # 2) 매도 고갈: 바닥 뒤 하락일 평균 거래량 < 바닥 전 하락일 평균 × 0.8
    before = df.iloc[max(0, t - p["look"] // 3):t + 1]
    dvb = before.loc[before["Close"] < before["Open"], "Volume"].mean()
    dva = after.loc[after["Close"] < after["Open"], "Volume"].mean() if na else np.nan
    C["exhaust"] = bool(vol_ok and na >= max(3, p["base_min"] // 2) and np.isfinite(dva) and np.isfinite(dvb) and dvb > 0 and dva < 0.8 * dvb)
    if np.isfinite(dva) and np.isfinite(dvb) and dvb > 0:
        D["exhaust"] = f"하락일 거래량: 바닥 전 대비 {dva / dvb * 100:.0f}%"

    # 3) 매집: OBV 다이버전스 또는 바닥 뒤 상승일/하락일 거래량 비율
    obv = (np.sign(df["Close"].diff().fillna(0)) * df["Volume"]).cumsum()
    win0 = n - len(W)
    pl = [i + win0 for i in _pivots(W["Low"], p["k"], "low")]
    div = None
    for j in range(len(pl) - 1, 0, -1):
        b, a_ = pl[j], pl[j - 1]
        if b - a_ >= p["k"] and df["Low"].iloc[b] <= df["Low"].iloc[a_] * 1.03 and obv.iloc[b] > obv.iloc[a_]:
            div = (a_, b)
            break
    ud = None
    if na >= p["base_min"]:
        up = after.loc[after["Close"] >= after["Open"], "Volume"].sum()
        dn = after.loc[after["Close"] < after["Open"], "Volume"].sum()
        ud = up / dn if dn > 0 else None
    C["accum"] = bool(vol_ok and (div is not None or (ud is not None and ud >= 1.2)))
    parts = []
    if div:
        parts.append(f"OBV 상승 다이버전스 ({df.index[div[0]]:%Y-%m-%d} → {df.index[div[1]]:%Y-%m-%d})")
        marks["div"] = (df.index[div[0]], float(df["Low"].iloc[div[0]]), df.index[div[1]], float(df["Low"].iloc[div[1]]))
    if ud is not None:
        parts.append(f"바닥 뒤 상승일/하락일 거래량 {ud:.2f}배")
    if parts:
        D["accum"] = " · ".join(parts)

    # 4) 바닥 다지기: 바닥 뒤 base_min봉 이상, 박스 높이 제한, 저점 높아짐·변동폭 축소는 참고
    box_h = (box_high / trough - 1) * 100 if trough > 0 else 999
    C["base"] = bool(na >= p["base_min"] and box_h <= p["box_cap"])
    extra = []
    if na >= 4:
        half = after.iloc[na // 2:]
        if float(half["Low"].min()) > trough * 1.02:
            extra.append("저점 높아짐")
        a_t = float(atr.iloc[t]) if np.isfinite(atr.iloc[t]) else None
        if a_t and a_now < a_t * 0.85:
            extra.append("변동폭 축소")
    D["base"] = f"바닥 뒤 {na}{'일' if key == 'D' else '주' if key == 'W' else '개월'} · 박스 높이 {box_h:.0f}%" + (f" · {', '.join(extra)}" if extra else "")

    # 5) 스프링: 바닥 봉(또는 그 직후)이 직전 저점을 깼다가 3봉 안에 그 위로 마감
    prev_low_zone = df.iloc[max(0, t - p["look"] // 2):max(0, t - p["k"])]
    C["spring"] = False
    if len(prev_low_zone):
        sup = float(prev_low_zone["Low"].min())
        if trough < sup and t + 1 < n:
            back = df["Close"].iloc[t:min(n, t + 4)]
            if (back > sup).any():
                C["spring"] = True
                D["spring"] = f"직전 저점 {sup:,.2f} 이탈 후 {back.index[(back > sup).argmax()]:%Y-%m-%d} 회복"
                marks["spring"] = (df.index[t], sup)

    # 6) 추세 전환: 고점 → 낮아진 고점을 잇는 하락 추세선 돌파, 또는 이동평균 회복·상승 전환
    ph = [i for i in _pivots(df["High"], p["k"], "high") if pk <= i < n - 1]
    line = None
    if len(ph) >= 2:
        A = pk
        cands = [i for i in ph if i > A and df["High"].iloc[i] < peak]
        if cands:
            B = cands[-1] if cands[-1] < t else (cands[0])
            if B != A:
                slope = (df["High"].iloc[B] - peak) / (B - A)
                now_val = peak + slope * (n - 1 - A)
                if slope < 0 and now_val > trough:      # 이미 바닥 아래로 내려간 오래된 추세선은 의미 없음
                    line = (df.index[A], peak, df.index[-1], float(now_val))
                    marks["line"] = line
    ma = df["Close"].rolling(p["ma"], min_periods=p["ma"] // 2).mean()
    ma_up = np.isfinite(ma.iloc[-1]) and close > ma.iloc[-1] and ma.iloc[-1] > ma.iloc[-4]
    broke = line is not None and close > line[3]
    C["trend"] = bool(broke or ma_up)
    D["trend"] = ", ".join(x for x in ((f"하락 추세선({line[3]:,.2f}) 돌파" if broke else ""),
                                       (f"{p['ma']}{'일' if key == 'D' else '주' if key == 'W' else '개월'} 이동평균 위 + 상승 전환" if ma_up else "")) if x) or \
        (f"하락 추세선 {line[3]:,.2f} 아래" if line else "추세선 없음")

    # 돌파 거래량(참고): 추세선(없으면 이동평균)을 마지막으로 뚫고 올라온 봉의 거래량 ÷ 그 전 평균 — ✅ 여부는 바꾸지 않음
    brk = None
    if C["trend"]:
        if broke:
            ref = pd.Series([line[1] + (line[3] - line[1]) * (i - pk) / max(1, n - 1 - pk) for i in range(n)], index=df.index)
            first = pk + 1
        else:
            ref, first = ma, max(1, t)
        for i in range(n - 1, first - 1, -1):
            if df["Close"].iloc[i] > ref.iloc[i] and df["Close"].iloc[i - 1] <= ref.iloc[i - 1]:
                va, v = vavg.iloc[i], float(df["Volume"].iloc[i])
                if np.isfinite(va) and va > 0 and v > 0:
                    brk = dict(date=df.index[i], ratio=v / float(va), ok=v / float(va) >= BREAK_VOL, what="추세선" if broke else "이동평균")
                break
        if brk:
            D["trend"] += (f" · {brk['date']:%Y-%m-%d} {brk['what']} 돌파 봉 거래량 평균의 {brk['ratio']:.1f}배 "
                           + ("(👍 거래량 동반)" if brk["ok"] else "(⚠️ 거래량 부족 — 다시 밀릴 수 있어 주의)"))

    # 7) 반등 캔들: 최근 5봉 중 박스 아래쪽(하단 35%)에서 망치형 또는 상승 장악형
    C["candle"] = False
    lo_zone = trough + 0.35 * max(box_high - trough, 3 * a_now)
    for i in range(max(1, n - 5), n):
        o, h, l, c = (float(df[x].iloc[i]) for x in ("Open", "High", "Low", "Close"))
        po, pc = float(df["Open"].iloc[i - 1]), float(df["Close"].iloc[i - 1])
        rng, body = h - l, abs(c - o)
        hammer = rng > 0 and (min(o, c) - l) >= max(2 * body, 0.5 * rng) and (c - l) >= 0.6 * rng
        engulf = pc < po and c > o and c >= po and o <= pc
        if l <= lo_zone and (hammer or engulf):
            C["candle"] = True
            D["candle"] = f"{df.index[i]:%Y-%m-%d} {'망치형' if hammer else '상승 장악형'}"
            marks["candle"] = df.index[i]

    # 단계
    ev = sum(C[k] for k in ("climax", "exhaust", "accum", "base", "spring", "candle"))
    vol_ev = sum(C[k] for k in VOL_CHECKS)
    vol_wait = False                              # 가격은 바닥 확인 조건을 채웠는데 거래량 흔적이 없음
    if dd > -p["dd_min"] / 100:
        lvl = -1
    elif na >= p["base_min"] and close > trough * (1 + p["box_cap"] / 100):
        lvl = 3                                   # 바닥 뒤 이미 박스 범위를 넘어 크게 반등 → 지금은 바닥 구간이 아님
    elif na < max(2, p["base_min"] // 3) or close <= trough * 1.02:
        lvl = 0
    elif C["base"] and C["trend"] and ev >= 3:
        vol_wait = vol_ev == 0
        lvl = 1 if vol_wait else 2
    elif C["base"] or ev >= 2:
        lvl = 1
    else:
        lvl = 0
    return dict(key=key, name=p["name"], ok=True, df=df, lvl=lvl, ma=ma, obv=obv, ma_n=p["ma"], stage="⏳ 거래량 확인 대기" if vol_wait else STAGE[lvl], vol_wait=vol_wait, vol_ev=vol_ev, brk=brk, C=C, D=D, marks=marks, ev=ev,
                partial=partial,
                dd=dd * 100, peak=peak, trough=trough, box_high=box_high, close=close, atr=a_now, n_after=na,
                trough_date=df.index[t])


def _drop_today(daily, ticker):
    """차트 해석은 '마감된 봉'까지만: 거래소 현지 날짜로 오늘 봉은 장이 끝나기 전(마감 + 20분)까지만 뺌.
    (스윙 탭과 같은 기준 — 미국장은 뉴욕 16:00, 국내는 15:30, 코인은 UTC 0시 마감)"""
    tk = str(ticker or "").upper()
    if tk.endswith((".KS", ".KQ")):
        tz, close_h, close_m = "Asia/Seoul", 15, 30
    elif tk.endswith(("-USD", "-KRW")) or "/" in tk:
        tz, close_h, close_m = "UTC", 24, 0           # 코인 일봉은 UTC 0시(한국 오전 9시) 마감 → 오늘 봉은 항상 진행 중
    else:
        tz, close_h, close_m = "America/New_York", 16, 0
    now = pd.Timestamp.now(tz=tz)
    today = now.normalize()
    closed = now >= today + pd.Timedelta(hours=close_h, minutes=close_m + 20)
    cut = today.tz_localize(None) + (pd.Timedelta(days=1) if closed else pd.Timedelta(0))
    return daily[daily.index.normalize() < cut]


def peak_info(raw):
    """52주·6년 최고가와 고점 대비 하락률 (전일 종가 기준)"""
    d = raw.get("ohlcv")
    if d is None or not len(d):
        return None
    d = _drop_today(d, raw.get("ticker"))
    if not len(d):
        return None
    last = float(d["Close"].iloc[-1])
    y1 = d[d.index > d.index[-1] - pd.DateOffset(years=1)]
    h1 = y1["High"].idxmax()
    ha = d["High"].idxmax()
    return dict(last=last, asof=d.index[-1], hi52=float(y1.loc[h1, "High"]), hi52_date=h1, dd52=(last / float(y1.loc[h1, "High"]) - 1) * 100,
                hi_all=float(d.loc[ha, "High"]), hi_all_date=ha, dd_all=(last / float(d.loc[ha, "High"]) - 1) * 100,
                years=(d.index[-1] - d.index[0]).days / 365.25)


def bottom_analysis(raw, crypto=False):
    daily = raw.get("ohlcv")
    if daily is None or not len(daily):
        return dict(ok=False, why="가격 자료 없음")
    daily = _drop_today(daily, raw.get("ticker"))
    if not len(daily):
        return dict(ok=False, why="가격 자료 없음")
    asof = daily.index[-1]
    tk = str(raw.get("ticker") or "").upper()
    tz = "Asia/Seoul" if tk.endswith((".KS", ".KQ")) else "UTC" if (tk.endswith(("-USD", "-KRW")) or "/" in tk) else "America/New_York"
    today = pd.Timestamp.now(tz=tz).normalize().tz_localize(None)
    R = {k: analyze_tf(daily, k, crypto, today) for k in ("M", "W", "D")}
    lv = {k: (R[k]["lvl"] if R[k]["ok"] else None) for k in R}
    w, d = lv["W"], lv["D"]
    if w is None:
        w = d
    if w is None:
        return dict(ok=False, why="가격 자료 부족", tf=R)
    dd_ = -1 if d is None else d
    if w == 2 and dd_ in (1, 2):
        overall, buy = "✅ 분할 매수 유효 구간", True
    elif w == 2 and dd_ == -1:
        overall, buy = "✅ 분할 매수 유효 (주봉 바닥 확인 · 일봉은 하락 없이 오르는 중)", True
    elif w == 2 and dd_ == 0:
        overall, buy = "⏳ 주봉 바닥은 확인 · 일봉은 아직 하락 중 — 일봉 바닥을 기다리기", False
    elif w == 1 and dd_ == 2:
        overall, buy = "✅ 분할 매수 유효 (초기 — 주봉 바닥은 아직 형성 중)", True
    elif w == 3 or (w == -1 and dd_ == 3):
        overall, buy = "↗️ 바닥에서 이미 크게 반등 — 추격하지 말고 새 바닥 박스(눌림)를 기다리기", False
    elif any(R[k].get("vol_wait") for k in ("W", "D")):
        overall, buy = "⏳ 거래량 확인 대기 — 가격은 바닥 모양이지만 거래량 흔적(투매·매도 고갈·매집)이 없음", False
    elif w in (1, 2) or dd_ in (1, 2):
        overall, buy = "⏳ 바닥 형성 중 — 확인될 때까지 기다리기", False
    elif w == -1 and dd_ in (-1, 3):
        overall, buy = "➖ 큰 하락이 없어 바닥 분석 대상이 아님 (상승·횡보 중)", False
    else:
        overall, buy = "🔻 하락 중 — 바닥 신호 없음, 매수 보류", False
    # 기준 박스: '바닥 다지기'가 확인된 차트만 (주봉 우선, 없으면 일봉). 박스가 없으면 구간을 만들지 않음
    base_k = next((k for k in ("W", "D") if R[k]["ok"] and R[k]["lvl"] in (1, 2) and R[k]["C"].get("base")), None)
    zones = None
    if base_k:
        b = R[base_k]
        lo, hi = b["trough"], b["box_high"]
        h = max(hi - lo, 3 * b["atr"])
        c = b["close"]
        if c > hi:            # 박스 위로 돌파한 뒤
            z = [("1차 30%", hi, hi * 1.03, "박스 돌파 후 되돌림"), ("2차 30%", lo + 0.35 * h, lo + 0.6 * h, "박스 중간"),
                 ("3차 40%", lo, lo + 0.15 * h, "바닥 재시험")]
        else:
            z = [("1차 30%", lo + 0.35 * h, lo + 0.6 * h, "박스 중간"), ("2차 30%", lo + 0.15 * h, lo + 0.35 * h, "박스 아래쪽"),
                 ("3차 40%", lo, lo + 0.15 * h, "바닥 재시험")]
        zones = dict(base=base_k, base_name=b["name"], low=lo, high=hi, rows=z, fail=lo,
                     fail_now=c < lo, now_in=[r[0] for r in z if r[1] <= c <= r[2]])
    return dict(ok=True, tf=R, overall=overall, buy=buy, zones=zones, asof=asof,
                no_box=("바닥 다지기(박스권)가 아직 확인되지 않아 분할 매수 구간을 정하지 않았어요" if not zones else None),
                month_note=(R["M"]["stage"] if R["M"]["ok"] else R["M"].get("why")))


def fetch_ohlcv(ticker, yf=None):
    """바닥 분석에 필요한 일봉만 (오늘의 매수 후보처럼 여러 종목을 빠르게 볼 때)"""
    if yf is None:
        import yfinance as yf
    h = yf.Ticker(ticker).history(period="6y", auto_adjust=False)
    o = h[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
    if getattr(o.index, "tz", None) is not None:
        o.index = o.index.tz_localize(None)
    return {"ticker": ticker, "ohlcv": o}


def bottom_brief(ba):
    """한 줄 요약용: 종합 판정 + 주봉/일봉 단계 + 일봉·주봉 흔적"""
    if not ba.get("ok"):
        return None
    tf = ba["tf"]
    row = {"바닥 판정": ba["overall"].split(" — ")[0].split(" (")[0]}
    for k in ("W", "D"):
        row[tf[k]["name"]] = tf[k]["stage"] if tf[k].get("ok") else "-"
    for c, lab in CHECK_LABEL.items():
        w = tf["W"]["C"].get(c) if tf["W"].get("ok") else None
        d = tf["D"]["C"].get(c) if tf["D"].get("ok") else None
        row[lab] = ("✅" if d else "❌") + "/" + ("✅" if w else "❌")
    return row
'''


def _lt_mod():
    """판정 엔진(longterm) — app.py 안에 내장된 사본을 씀 (longterm.py 파일을 따로 올리지 않아도 됨)"""
    import sys as _sys
    import types as _types
    import hashlib as _hl
    # 앱을 새로 올려도 Streamlit 서버가 이전 엔진을 메모리에 들고 있을 수 있음 → 엔진 코드 내용으로 이름을 달리해서 항상 최신 엔진을 씀
    name = "longterm_app_" + _hl.md5(_LT_SRC.encode("utf-8")).hexdigest()[:10]
    mod = _sys.modules.get(name)
    if mod is None:
        try:
            mod = _types.ModuleType(name)
            _app = globals().get("__file__") or os.path.join(os.getcwd(), "app.py")
            mod.__file__ = os.path.abspath(_app)              # 설정·기록 파일 위치 = app.py 폴더
            exec(compile(_LT_SRC, "longterm(app 내장)", "exec"), mod.__dict__)
            _sys.modules[name] = mod
        except Exception as e:
            st.error(f"장기 투자 판정 엔진을 준비하지 못했어요 ({type(e).__name__}: {e}).")
            return None
    return mod


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _lt_fetch(ticker, ver=""):
    """ver(엔진 버전)가 바뀌면 예전 엔진이 받아 둔 자료(6시간 저장)를 쓰지 않음"""
    return _lt_mod().fetch(ticker, yf)


def _lt_resolve(q):
    """입력(티커 · 한글/영문 이름 · 6자리 종목코드) → (티커 후보 목록, 안내문)"""
    import re as _re
    q = (q or "").strip()
    if not q:
        return [], ""
    if _re.fullmatch(r"\d[0-9A-Za-z]{4}\d", q):                      # 국내 종목코드 (0126Z0처럼 영문자가 섞인 새 코드 포함)
        q = q.upper()
        return [q + ".KS"], f"{q} → {q}.KS (코스닥이면 {q}.KQ로 입력)"
    names = {}
    for g in full_universe(top=None).values():
        for items in g.values():
            for t, n in items:
                names.setdefault(t, n)
    key = lambda x: _re.sub(r"[\s·.\-()]", "", str(x)).lower()  # noqa: E731
    k = key(q)
    exact = [t for t, n in names.items() if key(n) == k]
    if exact:
        return exact[:1], f"'{q}' → {exact[0]}"
    if _re.fullmatch(r"[A-Za-z0-9.\-^=]+", q):                     # 티커처럼 생겼으면 그대로
        return [q.upper()], ""
    part = [t for t, n in names.items() if k and k in key(n)]
    if part:
        return part[:8], f"'{q}'와 비슷한 종목: " + ", ".join(f"{names[t]}({t})" for t in part[:8])
    try:                                                               # 영문 이름이면 야후 검색
        res = yf.Search(q, max_results=5).quotes
        cand = [x["symbol"] for x in res if x.get("symbol")]
        if cand:
            return cand, f"야후 검색 '{q}': " + ", ".join(f"{x.get('shortname') or x.get('longname') or x['symbol']}({x['symbol']})" for x in res[:5])
    except Exception:
        pass
    return [], f"'{q}'에 해당하는 종목을 못 찾았어요. 티커(예: NET)나 종목코드(예: 005930)로 입력해 주세요. 한글 이름은 앱 종목 목록에 있는 것만 찾아요."


def _lt_hint(tk):
    """앱 종목 목록의 섹터 이름 (유형 자동 추정 단서)"""
    for mk, g in full_universe(top=None).items():
        for sec, items in g.items():
            if any(t == tk for t, _ in items):
                return sec
    return None


def _lt_inputs(tk):
    return {k: st.session_state.get(f"lt_in_{k}_{tk}") for k in ("nrr", "cet1", "backlog", "consensus")}


def _lt_watch(LT):
    """저장소 watchlist.csv(Actions가 주 1회 기록) + 이 세션에서 저장한 것"""
    base = LT.read_watch()
    extra = st.session_state.get("lt_rows")
    if extra is not None and len(extra):
        for r in extra.to_dict("records"):
            base = LT.upsert(base, r)
    return base


def _lt_save(LT, row):
    df = st.session_state.get("lt_rows")
    df = LT.upsert(df if df is not None else pd.DataFrame(columns=LT.WATCH_COLS), row)
    st.session_state["lt_rows"] = df
    try:                                   # 앱 서버 파일에도 (Streamlit Cloud는 재시작하면 지워짐 → 다운로드로 보관)
        LT.upsert(LT.read_watch(), row).to_csv(LT.WATCH_FILE, index=False, encoding="utf-8-sig")
    except Exception:
        pass


def _lt_wl_get():
    return [x for x in str(st.query_params.get("wl", "")).split(",") if x]


def _lt_wl_set(lst):
    v = ",".join(dict.fromkeys(x.strip().upper() for x in lst if x.strip()))
    if st.query_params.get("wl", "") != v:
        st.query_params["wl"] = v


def _lt_peak_line(LT, raw, cur):
    """📍 52주·6년 최고가와 고점 대비 하락률 (전일 종가 기준)"""
    try:
        pk = LT.peak_info(raw)
    except Exception:
        pk = None
    if not pk:
        return
    yrs = f"{pk['years']:.0f}년" if pk["years"] < 5.9 else "6년"
    st.markdown(f"📍 **52주 최고가** {LT.fmt_px(pk['hi52'], cur)} ({pd.Timestamp(pk['hi52_date']):%Y-%m-%d}) → 전일 종가 {LT.fmt_px(pk['last'], cur)} · "
                f"**고점 대비 {pk['dd52']:+.1f}%**  ·  {yrs} 최고가 {LT.fmt_px(pk['hi_all'], cur)} ({pd.Timestamp(pk['hi_all_date']):%Y-%m-%d}) 대비 {pk['dd_all']:+.1f}%")


def _lt_card(LT, r, raw=None):
    v = r["verdict"]
    box = {"🟢": st.success, "🟡": st.warning, "🟠": st.warning, "🔴": st.error, "⚪": st.info}[v]
    sc = r["score"]
    pd_ = f" ({pd.Timestamp(r['price_date']):%m-%d})" if r.get("price_date") is not None else ""
    box(f"### {v} {r['verdict_text']}\n**{r['name']} ({r['ticker']})** · 전일 종가{pd_} {LT.fmt_px(r['price'], r['currency'])}"
        + (f" · 점수 **{int(round(sc))} / 100**" if (np.isfinite(sc) and v != "⚪") else ""))
    if v != "⚪" and (r.get("reasons_down") or r.get("reasons_up")):
        st.markdown((f"📉 **점수를 깎은 주 원인**: {' · '.join(r['reasons_down'])}" if r.get("reasons_down") else "")
                    + ("  \n" if r.get("reasons_down") and r.get("reasons_up") else "")
                    + (f"📈 **점수를 올린 항목**: {' · '.join(r['reasons_up'])}" if r.get("reasons_up") else ""))
    for mx, why in (r.get("caps") or []):
        st.warning(f"⛔ 등급 상한 {mx}: {why}")
    if raw is not None:
        _lt_peak_line(LT, raw, r["currency"])
        st.markdown(f"📅 **{earnings_label(raw.get('calendar'), r['ticker'])}**")
        st.caption("실적일은 야후 예상일이라 바뀔 수 있어요 (미국 종목은 현지 날짜) · 국내는 잠정실적이 더 일찍 나올 수 있으니 공시도 확인하세요 · "
                   "판정과 점수에는 반영하지 않아요")
    G = r["cfg"]["grades"]
    st.caption(f"등급 기준: 🟢 {G['🟢']}점 이상 · 🟡 {G['🟡']}–{G['🟢'] - 1}점 · 🟠 {G['🟠']}–{G['🟡'] - 1}점 · 🔴 {G['🟠']}점 미만 · "
               "적자 기업은 최대 🟠 · 최신 실적 미반영·부채 과다는 최대 🟡 · 영업현금흐름 마이너스는 최대 🟠")
    for c in r["cond"]:
        st.markdown(f"- 🔁 {c}")


def _lt_detail(LT, r):
    rows = []
    for x in r["rows"]:
        rows.append({"지표": x["지표"], "지금": x["값"], f"과거 범위 (약 {r['hist_years']:.0f}년)": x["과거범위"],
                     "지금 위치": x["위치"] if x["위치"] != "-" else (x["why"] or "-"), "점수": x["점수"], "비중": f"{x['가중치']}%"})
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    bad, good, src = r.get("roe_band") or (5, 20, None)
    st.caption("PER·PBR은 이 종목의 과거와 비교해 낮을수록, 배당수익률은 높을수록 높은 점수 · "
               f"ROE는 {bad:g}% 이하 0점 ~ {good:g}% 이상 100점" + (f" ({src} 업종 기준 — 자본을 많이 쓰는 업종은 기준을 낮춤)" if src else "") + " · "
               "선행 PER이 지금 PER보다 낮으면(이익 증가 예상) 높은 점수 · 자료 없는 지표는 빼고 나머지로 평균")
    if r["flags"]:
        st.markdown(f"**🔎 값 확인 필요** (야후 값과 재무제표로 직접 계산한 값이 크게 다름 → 그 지표는 최대 {r['cfg'].get('flag_cap', 50)}점)")
        for k, t in r["flags"].items():
            st.markdown(f"- {LT.LABEL[k]}: {t}")
    nm = {"per": "PER", "pbr": "PBR", "roe": "ROE", "dy": "배당수익률"}
    ok_ = [nm[k] for k in dict.fromkeys(r.get("compared") or []) if k not in r["flags"] and k in nm]
    if ok_:
        st.caption(f"✅ 야후 값과 재무제표 계산 값이 서로 맞아요 ({'·'.join(ok_)} 대조)")
    elif not r["flags"]:
        st.caption("ℹ️ 대조할 야후 값이 없어 재무제표로 직접 계산한 값만 썼어요 (교차 확인 못 함)")
    _lt_safety(LT, r)
    for n in r["notes"]:
        st.caption(f"ℹ️ {n}")
    st.caption((f"출처: Yahoo Finance · 재무 기준 {pd.Timestamp(r['fin_date']):%Y-%m-%d} ({r['fin_kind']})" if r["fin_date"] is not None
                else "출처: Yahoo Finance")
               + (f" · 전일 종가 {pd.Timestamp(r['price_date']):%Y-%m-%d} 기준 (야후 PER·PBR도 이 가격으로 환산)" if r["price_date"] is not None else "") + f" · 조회 {r['fetched']}"
               + " · 과거 범위는 야후 연간 재무 기준이라 약 3~4년")
    if r["next_check"] is not None:
        st.markdown(f"**📅 다음 점검**: {pd.Timestamp(r['next_check']):%Y-%m-%d} ({r['next_src']})")


def _big_money(x, cur):
    if x is None or not np.isfinite(x):
        return "-"
    a, sg = abs(x), "-" if x < 0 else ""
    if cur == "KRW":
        return f"{sg}{a / 1e12:,.1f}조원" if a >= 1e12 else f"{sg}{a / 1e8:,.0f}억원"
    u = "$" if cur in ("USD", "") else cur + " "
    return f"{sg}{u}{a / 1e9:,.2f}B" if a >= 1e9 else f"{sg}{u}{a / 1e6:,.0f}M"


def _lt_safety(LT, r):
    """재무 안전 점검: 점수에 더하지 않고, 위험하면 등급 상한만 검"""
    sf, cur = r.get("safety") or {}, r.get("currency") or ""
    if not any(sf.get(k) is not None for k in ("ocf", "fcf", "de")):
        st.caption("🧱 재무 안전 점검: 야후에 현금흐름·부채 자료가 없어 건너뜀")
        return
    S = r["cfg"].get("safety") or {}
    fin = (r.get("sector") or "") in (S.get("skip_sector") or [])
    rows = []
    if sf.get("ocf") is not None:
        rows.append({"항목": f"영업활동 현금흐름 ({sf.get('ocf_kind') or ''})", "값": _big_money(sf["ocf"], cur),
                     "판단": "금융업은 판단 제외" if fin else ("✅ 플러스" if sf["ocf"] > 0 else "⛔ 마이너스 → 최대 🟠")})
    if sf.get("fcf") is not None:
        rows.append({"항목": "잉여현금흐름 (영업현금 − 설비투자)", "값": _big_money(sf["fcf"], cur),
                     "판단": "✅ 플러스" if sf["fcf"] > 0 else "ℹ️ 마이너스 (투자 확대 중일 수 있음 · 등급 영향 없음)"})
    if sf.get("de") is not None:
        lim = next((v for k, v in (S.get("de_max_industry") or {}).items() if k and k in (r.get("industry") or "")), None) \
            or (S.get("de_max_sector") or {}).get(r.get("sector") or "") or S.get("de_max")
        rows.append({"항목": "부채비율 (총차입금 ÷ 자기자본)", "값": f"{sf['de']:.0f}%",
                     "판단": "금융업은 판단 제외" if fin else (f"✅ 기준 {lim:.0f}% 이하" if sf["de"] <= lim else f"⚠️ 기준 {lim:.0f}% 초과 → 최대 🟡")})
    if sf.get("accrual") is not None:
        bad = sf["accrual"] > S.get("accrual_ratio", 1.5)
        rows.append({"항목": "이익의 현금 뒷받침 (순이익 ÷ 영업현금흐름)", "값": f"{sf['accrual']:.2f}배",
                     "판단": "⚠️ 순이익이 현금보다 훨씬 큼 — 평가이익 등 비현금 이익 가능성 (등급 영향 없음)" if bad else "✅ 현금으로 뒷받침됨"})
    st.markdown("**🧱 재무 안전 점검** (점수에 더하지 않고, 위험하면 등급 상한만 걸어요)")
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)


def _lt_plan(LT, r):
    P = r["cfg"]["plan"]
    st.markdown("#### 🧺 분할 매수 계획 (🟢일 때만)")
    c1, c2 = st.columns(2)
    sat = c1.number_input("위성 계좌 금액 (원)", min_value=0.0, value=float(st.session_state.get("lt_sat", 1_000_000.0)), step=100_000.0, key="lt_sat")
    mw = c2.number_input("종목당 최대 비중 (위성 계좌 대비 %)", min_value=1.0, max_value=100.0, value=float(P["max_weight"]), step=5.0, key="lt_mw")
    cur = r["currency"]
    rate = 1.0 if cur == "KRW" else (KRW_RATE if cur == "USD" else None)
    if rate is None:
        st.caption(f"{cur} 환율을 몰라 금액을 원화로만 보여 드려요.")
    pl = LT.plan(r, sat / (rate or 1.0), mw)
    won = lambda x: f"₩{x * (rate or 1.0):,.0f}"  # noqa: E731
    st.markdown(f"이 종목 최대 금액: **{won(pl['cap'])}** (위성 계좌의 {pl['max_weight']:g}%)" + (f" · 환율 {KRW_RATE:,.0f}" if cur == "USD" else ""))
    st.dataframe(pd.DataFrame([{"차수": x["차수"], "비중": x["비중"], "금액": won(x["금액"]) + (f" ({LT.fmt_px(x['금액'], cur)})" if cur == "USD" else ""),
                                "약 몇 주": f"{x['금액'] / r['price']:.2f}" if (r["price"] and rate) else "-", "조건": x["조건"]} for x in pl["rows"]]),
                 hide_index=True, use_container_width=True)
    st.caption("2·3차는 '시간(2~3개월)' 또는 '추가 하락' 중 먼저 오는 쪽. 그 전에 판정이 🟡 이하로 바뀌면 추가 매수를 멈추고 다시 점검 · "
               "1주가 안 되면 토스 소수점 매수(시장가)로")


def _lt_bottom_chart(LT, ba, key, height=620):
    """캔들 + 거래량 + OBV, 흔적마다 표시: ▲투매 · ★속임수 하락 · ◆반등 캔들 · 보라선 OBV 다이버전스 · 점선 하락 추세선 · 이동평균 · 바닥 박스 · 매수 구간"""
    t = ba["tf"][key]
    if not t.get("ok"):
        st.caption(t.get("why", "자료 부족"))
        return
    df = t["df"]
    show = df.iloc[-{"D": 250, "W": 156, "M": 72}[key]:]
    x0s = show.index[0]
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.62, 0.19, 0.19], vertical_spacing=0.025,
                        subplot_titles=(None, "거래량 (주황 = 투매 봉)", "OBV (거래량 누적 · 매집 흔적)"))
    fig.add_trace(go.Candlestick(x=show.index, open=show["Open"], high=show["High"], low=show["Low"], close=show["Close"],
                                 name=t["name"], increasing_line_color="#e03131", decreasing_line_color="#1971c2"), row=1, col=1)
    ma = t["ma"].reindex(show.index)
    fig.add_trace(go.Scatter(x=show.index, y=ma, mode="lines", line=dict(color="#868e96", width=1.2),
                             name=f"{t['ma_n']}{'일' if key == 'D' else '주' if key == 'W' else '개월'} 이동평균 (추세 전환)"), row=1, col=1)
    mk = t["marks"]
    vc = ["#e03131" if c >= o else "#1971c2" for o, c in zip(show["Open"], show["Close"])]
    if "climax" in mk:
        ci = show.index.get_indexer([mk["climax"]], method="nearest")[0]
        if 0 <= ci < len(vc) and abs((show.index[ci] - mk["climax"]).days) <= {"D": 3, "W": 7, "M": 31}[key]:
            vc[ci] = "#f76707"
    fig.add_trace(go.Bar(x=show.index, y=show["Volume"], marker_color=vc, name="거래량", opacity=0.7, showlegend=False), row=2, col=1)
    fig.add_trace(go.Scatter(x=show.index, y=t["obv"].reindex(show.index), mode="lines", line=dict(color="#ae3ec9", width=1.2),
                             name="OBV", showlegend=False), row=3, col=1)
    lvl = t["lvl"]
    if lvl in (1, 2) and t["C"].get("base"):     # 바닥 박스 (바닥 다지기 확인 시)
        fig.add_shape(type="rect", x0=max(t["trough_date"], x0s), x1=show.index[-1], y0=t["trough"], y1=t["box_high"],
                      line=dict(color="#2f9e44", width=1), fillcolor="rgba(47,158,68,0.07)", row=1, col=1)
    if lvl >= 0:
        fig.add_hline(y=t["trough"], line=dict(color="#c92a2a", dash="dash", width=1), row=1, col=1,
                      annotation_text="바닥 (깨지면 실패 경고)", annotation_position="bottom left")
    if "line" in mk and mk["line"][0] >= x0s:
        a0, y0, a1, y1 = mk["line"]
        fig.add_trace(go.Scatter(x=[a0, a1], y=[y0, y1], mode="lines", line=dict(color="#f08c00", dash="dot", width=1.5),
                                 name="하락 추세선 (돌파 = 추세 전환)"), row=1, col=1)

    def _pt(dt, price, sym, col, name, label):
        if dt is not None and dt >= x0s:
            fig.add_trace(go.Scatter(x=[dt], y=[price], mode="markers+text", text=[label], textposition="bottom center",
                                     textfont=dict(size=11, color=col), marker=dict(symbol=sym, size=14, color=col), name=name), row=1, col=1)
    if "climax" in mk:
        cdt = show.index[show.index.get_indexer([mk["climax"]], method="nearest")[0]]
        _pt(cdt, float(show.loc[cdt, "Low"]) * 0.97, "triangle-up", "#f76707", "투매 흔적", "투매")
    if "spring" in mk:
        _pt(mk["spring"][0], mk["spring"][1] * 0.98, "star", "#2f9e44", "속임수 하락 후 회복", "스프링")
    if "candle" in mk:
        _pt(mk["candle"], float(df.loc[mk["candle"], "Low"]) * 0.97, "diamond", "#1c7ed6", "반등 캔들", "반등캔들")
    if "div" in mk and mk["div"][0] >= x0s:
        d0, p0_, d1, p1_ = mk["div"]
        fig.add_trace(go.Scatter(x=[d0, d1], y=[p0_, p1_], mode="lines+markers", line=dict(color="#ae3ec9", width=2),
                                 name="매집: 가격 저점 (OBV는 높아짐)"), row=1, col=1)
        ob = t["obv"]
        fig.add_trace(go.Scatter(x=[d0, d1], y=[float(ob.loc[d0]), float(ob.loc[d1])], mode="lines+markers",
                                 line=dict(color="#ae3ec9", width=2), showlegend=False), row=3, col=1)
    if lvl >= 0 and t["n_after"] > 0 and t["C"].get("exhaust"):      # 매도 고갈 구간 (바닥 뒤 거래량 감소)
        fig.add_vrect(x0=max(t["trough_date"], x0s), x1=show.index[-1], fillcolor="rgba(250,176,5,0.07)", line_width=0, row=2, col=1)
    fig.update_layout(height=height, xaxis_rangeslider_visible=False, margin=dict(l=10, r=10, t=40, b=10),
                      legend=dict(orientation="h", y=1.08, font=dict(size=11)), showlegend=True)
    st.plotly_chart(fig, use_container_width=True)


_BIG_CSS = ("font-size:1.25rem;font-weight:700;line-height:1.55;padding:0.6rem 0.9rem;margin:0.3rem 0 0.6rem 0;"
            "border-left:5px solid {c};border-radius:6px;background:rgba(128,128,128,0.08)")


def _big_line(text, color="#868e96", size=None):
    css = _BIG_CSS.format(c=color) + (f";font-size:{size}" if size else "")
    st.markdown(f'<div style="{css}">{text}</div>', unsafe_allow_html=True)


def _josa(word, a, b):
    ch = word[-1] if word else "가"
    return a if ("가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28) else b


_STAGE_SHORT = {0: "아직 하락 중", 1: "바닥을 만드는 중", 2: "바닥 확인", 3: "바닥에서 이미 크게 반등", -1: "큰 하락 없음"}


def _tf_oneline(LT, t):
    """한 차트(월·주·일봉)의 근거를 한 줄로: 단계 · 보이는 흔적 · 아직 없는 핵심 흔적"""
    good = [LT.CHECK_LABEL[c] for c in LT.CHECK_LABEL if t["C"].get(c)]
    miss = [LT.CHECK_LABEL[c] for c in ("base", "trend") if not t["C"].get(c)]
    st_ = "거래량 확인 대기" if t.get("vol_wait") else _STAGE_SHORT.get(t.get("lvl"), t.get("stage", ""))
    s = f"{st_} (고점 대비 {t['dd']:.0f}%) · 흔적 {len(good)}/{len(LT.CHECK_LABEL)}개"
    if good:
        s += f" — {'·'.join(good)} ✅"
    if miss and t.get("lvl") in (0, 1):
        s += f" · {'·'.join(miss)}{_josa(miss[-1], '은', '는')} 아직"
    if t.get("vol_wait"):
        s += " · 거래량 흔적은 아직"
    if t.get("brk") and t.get("lvl") in (1, 2):
        s += " · 돌파 거래량 " + ("충분 👍" if t["brk"]["ok"] else "부족 ⚠️")
    return s


def _bottom_summary(LT, ba):
    """바닥 분석 전체를 초보자용 한 줄로 → (문장, 색)"""
    R = {k: ba["tf"][k] for k in ("M", "W", "D") if ba["tf"][k].get("ok")}
    by = {}
    for k in ("M", "W", "D"):
        if k in R:
            by.setdefault(_STAGE_SHORT.get(R[k].get("lvl"), R[k].get("stage", "")), []).append(R[k]["name"])
    names = lambda xs: "·".join(x.replace("봉", "") for x in xs) + "봉"
    part1 = ", ".join(f"{names(v)}은 {k}" for k, v in by.items())
    # 판단 기준 차트: 하락·바닥 단계에 있는 주봉 우선, 없으면 일봉 (큰 하락이 없거나 이미 반등했으면 생략)
    focus = next((R[k] for k in ("W", "D") if k in R and R[k].get("lvl") in (0, 1, 2)), None)
    part2 = ""
    if focus:
        lab = lambda c: LT.CHECK_LABEL[c].replace(" 흔적", "")
        src = [focus] + ([R["D"]] if "D" in R and R["D"] is not focus and R["D"].get("lvl") in (0, 1, 2) else [])
        good = [lab(c) for c in ("climax", "accum", "exhaust", "spring", "candle") if any(x["C"].get(c) for x in src)]
        miss = [lab(c) for c in ("base", "trend") if not focus["C"].get(c)]
        if good and miss:
            part2 = f"{'·'.join(good[:3])} 흔적은 보이지만 {'·'.join(miss)}{_josa(miss[-1], '이', '가')} 아직이에요"
        elif focus.get("vol_wait"):
            part2 = "가격은 바닥 모양을 갖췄지만 거래량 흔적(투매·매도 고갈·매집)이 아직 없어요"
        elif good:
            part2 = f"{'·'.join(good[:3])} 흔적에 바닥 다지기·추세 전환까지 갖춰졌어요"
        elif miss:
            part2 = f"뚜렷한 바닥 흔적이 없고 {'·'.join(miss)}도 아직이에요"
    ov = ba["overall"]
    if ba["buy"]:
        act, col = "👉 분할 매수 가능 구간", "#2f9e44"
    elif ov.startswith("⏳ 거래량"):
        act, col = "👉 거래량이 붙는지 확인하고 사기 (지금은 기다릴 때)", "#f08c00"
    elif ov.startswith("⏳"):
        act, col = "👉 지금은 기다릴 때 (바닥이 확인되면 초록으로 바뀌어요)", "#f08c00"
    elif ov.startswith("🔻"):
        act, col = "👉 매수 보류 (떨어지는 칼날)", "#e03131"
    elif ov.startswith("↗️"):
        act, col = "👉 추격 금지 · 눌림(새 바닥 박스) 기다리기", "#1971c2"
    else:
        act, col = "👉 바닥 분석 대상이 아니에요 (상승·횡보 중)", "#868e96"
    body = part1 + (". " + part2 if part2 else "") + "."
    return body, act, col


def _lt_bottom(LT, raw, r, crypto=False):
    st.markdown("### 📉 차트 바닥 분석 (스마트 머니 흔적)")
    try:
        ba = LT.bottom_analysis(raw, crypto=crypto)
    except Exception as e:
        st.error(f"바닥 분석을 하지 못했어요 ({type(e).__name__}: {e}).")
        return
    if not ba.get("ok"):
        st.info(f"바닥 분석 불가: {ba.get('why')}")
        return
    ov = ba["overall"]
    box = st.success if ov.startswith("✅") else st.warning if ov.startswith("⏳") else st.error if ov.startswith("🔻") else st.info
    tfs = " · ".join(f"{ba['tf'][k]['name']} {ba['tf'][k]['stage'] if ba['tf'][k]['ok'] else '자료 부족'}" for k in ("M", "W", "D"))
    box(f"#### {ov}\n{tfs}")
    try:
        _sb, _sa, _sc = _bottom_summary(LT, ba)
        st.markdown("**💬 한 줄 요약**")
        _big_line(f"{_sb}<br>{_sa}", _sc)
    except Exception:
        pass
    if ba.get("asof") is not None:
        pt = [ba["tf"][k]["name"] for k in ("W", "M") if ba["tf"][k].get("ok") and ba["tf"][k].get("partial")]
        st.caption(f"🕒 차트 해석 기준: {pd.Timestamp(ba['asof']):%Y-%m-%d} 봉까지 (장이 아직 안 끝났으면 오늘 봉은 빼고, 끝났으면 오늘 봉까지 봐요 — 스윙 탭과 같은 기준)"
                   + (f" · {'·'.join(pt)}은 이번 기간이 아직 안 끝나 마지막 미완성 봉을 빼고 봐요" if pt else ""))
    v = r["verdict"] if r else "⚪"
    if ba["buy"]:
        st.caption({"🟢": "가치 점수도 높고 차트 바닥도 확인 — 둘이 함께 맞는 구간이에요.",
                    "🟡": "차트 바닥은 확인, 가치 점수는 보통 — 1차는 작게 시작하는 게 무난해요.",
                    "🟠": "차트는 바닥이지만 가치 점수가 낮음 — 바닥 반등만 노리는 매매가 될 수 있어요.",
                    "🔴": "차트는 바닥이지만 가치 점수가 매우 낮음 — 크게 사기엔 근거가 약해요."}.get(v, ""))
    z = ba.get("zones")
    if z and z["fail_now"]:
        st.error(f"⚠️ 바닥 실패 경고: 지금 가격이 바닥({LT.fmt_px(z['low'], r['currency'] if r else '')}) 아래예요. "
                 "바닥이 아니었을 수 있으니 추가 매수 전에 다시 판단하세요.")
    # 근거 표
    rows = []
    for c in LT.CHECK_LABEL:
        row = {"흔적": LT.CHECK_LABEL[c]}
        for k in ("M", "W", "D"):
            t = ba["tf"][k]
            row[t["name"]] = ("✅" if t["C"].get(c) else "❌") if t.get("ok") else "-"
        row["판단 기준"] = LT.CHECK_HOW[c]
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    with st.expander("🔍 근거 상세 (날짜·거래량·추세선 값)"):
        for k in ("M", "W", "D"):
            t = ba["tf"][k]
            if not t.get("ok"):
                st.markdown(f"**{t['name']}**: {t.get('why')}")
                continue
            _big_line(f"{t['name']} 요약 · {_tf_oneline(LT, t)}", {0: "#e03131", 1: "#f08c00", 2: "#2f9e44", 3: "#1971c2"}.get(t.get("lvl"), "#868e96"),
                      size="1.08rem")
            st.markdown(f"**{t['name']} — {t['stage']}** · 고점 대비 {t['dd']:.0f}% · 바닥 {t['trough_date']:%Y-%m-%d} "
                        f"({LT.fmt_px(t['trough'], r['currency'] if r else '')})")
            for c, d in t["D"].items():
                st.markdown(f"- {'✅' if t['C'].get(c) else '❌'} {LT.CHECK_LABEL[c]}: {d}")
    tf_pick = st.radio("차트", ["일봉", "주봉", "월봉"], horizontal=True, key="lt_tf")
    try:
        _lt_bottom_chart(LT, ba, {"일봉": "D", "주봉": "W", "월봉": "M"}[tf_pick])
    except Exception as e:
        st.caption(f"차트를 그리지 못했어요 ({type(e).__name__}: {e})")
    st.caption("차트 표시: 🔶주황 거래량 막대·▲ = 투매 · ★ = 속임수 하락 후 회복 · ◆ = 반등 캔들 · 보라 선 = 매집(가격 저점은 낮은데 OBV 저점은 높아짐) · "
               "주황 점선 = 하락 추세선 · 회색 선 = 이동평균 · 초록 상자 = 바닥 박스 · 빨간 점선 = 바닥(실패 경고) · 노란 배경(거래량) = 매도 고갈 구간")
    st.caption("단계: 🔻 하락 중 → ⏳ 바닥 형성 중(바닥을 다시 안 깨고 버티는 중) → ✅ 바닥 확인(바닥 다지기 + 추세 전환 + 흔적 3개 이상, 그중 거래량 흔적 1개 이상) · ↗️ 바닥 후 크게 반등(추격 주의). "
               "주봉 바닥 확인 + 일봉 바닥 형성 이상이면 '분할 매수 유효'. ⚠️ 차트 흔적은 백테스트로 검증한 규칙이 아니라 차트를 대신 읽어 주는 체크리스트예요.")


@st.cache_data(ttl=3600, show_spinner=False)
def _lt_fetch_px(ticker, ver=""):
    return _lt_mod().fetch_ohlcv(ticker, yf)


def _lt_universe():
    """바닥 흔적을 훑을 개별주 목록 (국내·미국, ETF·코인 제외) → ((티커, 이름, 섹터, 시장), ...). 종목 고르는 칸과 같은 목록"""
    out = []
    for mk, g in full_universe().items():
        if not mk.startswith(("🇰🇷", "🇺🇸")):
            continue
        for sec, items in g.items():
            if sec.startswith("ETF"):
                continue
            for t, n in items:
                out.append((t, n, sec, "국내" if mk.startswith("🇰🇷") else "미국"))
    return tuple(dict((x[0], x) for x in out).values())


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _lt_bottom_rank(universe, ver=""):
    """전 종목 6년 일봉을 20개씩 묶어 받아 바닥 분석 → 흔적(✅) 개수로 순위. (6시간 저장)
    반환: (분석 결과, 조회 실패 종목 수 = 빈 자료 포함, 자료가 짧아 제외한 종목 수)"""
    LT = _lt_mod()
    rows, fails, short = [], 0, 0
    tick = [u[0] for u in universe]
    meta = {u[0]: u for u in universe}
    for i in range(0, len(tick), 20):
        part = tick[i:i + 20]
        try:
            big = yf.download(part, period="6y", interval="1d", group_by="ticker", auto_adjust=False, progress=False, threads=True, timeout=30)
        except Exception:
            fails += len(part)
            continue
        for t in part:
            try:
                d = big[t] if isinstance(big.columns, pd.MultiIndex) else big
                d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                if getattr(d.index, "tz", None) is not None:
                    d.index = d.index.tz_localize(None)
                if not len(d):                             # 오류 없이 빈 자료만 온 경우도 조회 실패
                    fails += 1
                    continue
                if len(d) < 260:
                    short += 1
                    continue
                ba = LT.bottom_analysis({"ohlcv": d, "ticker": t})
                br = LT.bottom_brief(ba)
                if not br:
                    short += 1
                    continue
                pk = LT.peak_info({"ohlcv": d, "ticker": t})
                n_ok = sum(str(v).count("✅") for k, v in br.items() if k in LT.CHECK_LABEL.values())
                _, nm, sec, mk = meta[t]
                cur = "KRW" if mk == "국내" else "USD"
                rows.append({"종목": f"{nm} ({t})", "시장": mk, "섹터": sec, "✅ 개수": n_ok,
                             "52주 고점": LT.fmt_px(pk["hi52"], cur) if pk else "-", "고점 대비": f"{pk['dd52']:+.1f}%" if pk else "-", **br,
                             "기준 봉": f"{pd.Timestamp(ba['asof']):%m-%d}" if ba.get("asof") is not None else "-",
                             "_lvl": (2 if ba["buy"] else 1 if ba["overall"].startswith("⏳") else 0 if ba["overall"].startswith("🔻") else -1),
                             "_skip": ba["overall"].startswith(("➖", "↗️"))})
            except Exception:
                fails += 1
        del big
    return rows, fails, short


def render_today_bottom():
    """🟢 오늘의 매수 아래: 전 종목 중 차트 바닥 흔적(✅)이 가장 많은 종목 (참고 · 매수 규칙과 별개)"""
    LT = _lt_mod()
    if LT is None:
        return
    st.divider()
    st.markdown("#### 📉 차트 바닥 흔적이 가장 좋은 종목 (참고)")
    uni = _lt_universe()
    st.caption(f"국내·미국 개별주 {len(uni)}개(섹터마다 최대 {SECTOR_TOP}개)를 🌱 장기 투자 탭과 같은 기준으로 훑어서, 바닥 흔적 ✅가 가장 많은 종목만 골라요. "
               "오늘의 매수 신호와는 별개예요 · 큰 하락이 없거나 이미 바닥에서 크게 오른 종목은 빼요.")
    if st.button("🔎 바닥 흔적 좋은 종목 찾기", key="today_bottom_btn", help="한 번 훑은 결과는 6시간 동안 저장해 두고 써요."):
        st.session_state["today_bottom_on"] = True
    if not st.session_state.get("today_bottom_on"):
        return
    rows, fails, short, step = [], 0, 0, 40
    bar = st.progress(0.0, text="차트 받아서 분석 준비 중...")
    for i in range(0, len(uni), step):                             # 40종목씩 나눠 저장 → 중간에 끊겨도 이어서 진행
        r_, f_, s_ = _lt_bottom_rank(uni[i:i + step], LT.VERSION)
        rows += r_
        fails += f_
        short += s_
        done = min(i + step, len(uni))
        bar.progress(done / len(uni), text=f"6년 차트 분석 중... {done}/{len(uni)}종목")
    bar.empty()
    counts = f"분석 {len(rows)}종목 · 조회 실패 {fails}종목 · 자료가 짧아 제외 {short}종목 (일봉 약 1년 미만)"
    cand = [r for r in rows if not r["_skip"]]
    if not cand:
        st.info("지금은 큰 하락 뒤 바닥 흔적이 보이는 종목이 없어요." if rows else "차트 자료를 받지 못해 분석한 종목이 없어요.")
        st.caption(counts)
        return
    cand.sort(key=lambda r: (-r["✅ 개수"], -r["_lvl"]))
    top_n = cand[0]["✅ 개수"]
    top = [r for r in cand if r["✅ 개수"] >= max(1, top_n - 2)][:10]
    best = [r["종목"] for r in cand if r["✅ 개수"] == top_n]
    st.success(f"✅가 가장 많은 종목 ({top_n}/14개): **{', '.join(best[:5])}**" + (f" 외 {len(best) - 5}개" if len(best) > 5 else ""))
    df = pd.DataFrame(top).drop(columns=["_lvl", "_skip"])
    st.dataframe(df, hide_index=True, use_container_width=True)
    st.caption("✅ 개수 = 흔적 7개 × (일봉 + 주봉) 중 ✅인 칸 수 (최대 14) · 흔적 칸은 '일봉/주봉' 순서 · 같은 개수면 바닥 단계가 높은 순 · "
               "마감된 봉까지만 해석 (장 중이면 오늘 봉 제외) · "
               f"{counts} · 차트와 분할 매수 구간은 🌱 장기 투자 탭에서 종목을 골라 보세요.")


def _lt_coin(LT, sym, name):
    """코인: 가격 지표 없이 차트 바닥 분석만 (야후 'BTC-USD' 같은 달러 시세, 일봉은 한국 시간 오전 9시 마감)"""
    ysym = sym.split("/")[0] + "-USD"
    with st.spinner(f"{name} 6년 차트 불러오는 중..."):
        try:
            raw = _lt_fetch_px(ysym, LT.VERSION)
        except Exception as e:
            st.error(f"{name} 시세를 불러오지 못했어요 ({type(e).__name__}).")
            return
    if raw is None or raw.get("ohlcv") is None or not len(raw["ohlcv"]):
        st.error(f"야후에서 {ysym} 시세를 찾지 못했어요.")
        return
    try:
        last = float(LT._drop_today(raw["ohlcv"], ysym)["Close"].iloc[-1])
    except Exception:
        last = None
    st.info(f"### 🪙 {name} ({ysym})\n전일 종가 {LT.fmt_px(last, 'USD')} · 코인은 PER 같은 가격 지표가 없어 **차트 바닥 분석만** 봐요 · "
            "변동성이 커서 '큰 하락'·'박스 높이' 기준을 주식보다 1.5~1.6배 넓게 잡아요")
    _lt_peak_line(LT, raw, "USD")
    st.divider()
    _lt_bottom(LT, raw, {"verdict": "⚪", "currency": "USD"}, crypto=True)


def render_longterm():
    st.title("🌱 장기 투자 (위성)")
    st.caption("종목을 고르면 ① **PER · 선행 PER · PBR · ROE · 배당수익률**로 지금 가격이 싼지 비싼지, "
               "② **일봉·주봉·월봉 차트**에서 투매·매집·바닥 다지기 흔적을 찾아 분할 매수 구간을 보여 줘요. "
               "스윙 매매(🟢 오늘의 매수)와는 별개인 위성 계좌용 화면이에요.")
    LT = _lt_mod()
    if LT is None:
        return
    cfg = LT.load_config()
    st.caption(f"판정 엔진 longterm.py {getattr(LT, 'VERSION', '?')} · 설정 파일 {'longterm_config.json 사용' if os.path.exists(LT.CONFIG_FILE) else '없음 (기본값)'}")
    t1, t2 = st.tabs(["🔎 종목 판정", "📋 관심 종목"])
    with t1:
        mode = st.radio("종목 고르기", ["📋 목록에서 선택", "⌨️ 직접 입력 (목록에 없는 종목)"], horizontal=True, key="lt_mode",
                        label_visibility="collapsed")
        q = ""
        if mode.startswith("📋"):
            m1, m2 = st.columns(2)
            mk = m1.selectbox("🌏 시장", [k for k in SCREEN_UNIVERSE if k.startswith(("🇰🇷", "🇺🇸", "🪙"))], key="lt_mkt")
            if mk.startswith("🪙"):                 # 코인: 섹터 없이 목록만 → 차트 바닥 분석만
                items = [x for g in SCREEN_UNIVERSE[mk].values() for x in g]
                coin = st.radio("🪙 코인", [t for t, _ in items], format_func=lambda t: f"{dict(items).get(t, t)} ({t.split('/')[0]})",
                                horizontal=True, key="lt_coin")
                _lt_coin(LT, coin, dict(items).get(coin, coin))
                tk = None
            else:
                uni_ = full_universe(mk)
                secs = [k for k in uni_ if not k.startswith("ETF")]   # ETF는 재무제표가 없어 제외
                sec = m2.selectbox("📂 섹터", secs, key=f"lt_sec_{mk}")
                items = uni_[sec]
                nm_ = dict(items)
                tk = pick_stock(f"🏢 {sec} 종목", [t for t, _ in items], key=f"lt_list_{mk}_{sec}", fmt=lambda t: f"{nm_.get(t, t)} ({t.replace('.KS', '')})")
                st.caption(f"섹터마다 큰 회사 위주로 최대 {SECTOR_TOP}개만 보여요 · 나머지 코스피200·S&P500 종목은 위의 '직접 입력'에 이름을 쓰면 나와요")
        else:
            q = st.text_input("티커 또는 종목 이름 (예: NET, 클라우드플레어, 005930)", value=st.session_state.get("lt_tk", ""), key="lt_tk")
            cand, why = _lt_resolve(q)
            if len(cand) > 1:
                tk = st.radio("어느 종목인가요?", cand, horizontal=True, key="lt_pick")
            else:
                tk = cand[0] if cand else ""
            if why:
                st.caption(why)
        if tk is None:
            pass
        elif not tk:
            if not (q or "").strip():
                st.info("티커나 종목 이름을 입력하세요. 국내는 005930.KS처럼 .KS/.KQ를 붙이거나 6자리 코드만 써도 돼요.")
        else:
            with st.spinner("PER·PBR·재무제표·배당 불러오는 중... (6시간 저장)"):
                try:
                    raw = _lt_fetch(tk, LT.VERSION)
                except Exception as e:
                    raw = None
                    st.error(f"데이터를 불러오지 못했어요 ({type(e).__name__}). 티커를 확인하거나 잠시 뒤 다시 시도하세요.")
            if raw is not None and (raw.get("close") is None or not len(raw.get("close"))) \
                    and not isinstance(raw.get("income_stmt"), pd.DataFrame):
                st.error(f"야후에서 '{tk}' 자료를 찾지 못했어요. 티커가 맞는지 확인해 주세요 (국내는 .KS/.KQ, 미국은 영문 티커).")
                raw = None
            elif raw is not None and isinstance(raw.get("income_stmt"), pd.DataFrame) and raw["income_stmt"].empty \
                    and isinstance(raw.get("quarterly_income_stmt"), pd.DataFrame) and raw["quarterly_income_stmt"].empty:
                st.warning(f"'{tk}'는 주가는 있지만 재무제표가 없어요 (ETF·지수·신규 상장 등). 장기 판정은 개별 기업만 가능해요.")
                raw = None
            if raw is not None:
                inp = {}
                try:
                    r = LT.evaluate(raw, cfg=cfg)
                except Exception as e:
                    r = None
                    st.error(f"판정하지 못했어요 ({type(e).__name__}: {e}).")
                if r is not None:
                    _lt_card(LT, r, raw)
                    _lt_detail(LT, r)
                    st.divider()
                    _lt_bottom(LT, raw, r)
                    st.divider()
                    s1, s2 = st.columns(2)
                    if s1.button("💾 오늘 판정 저장 + 관심 종목에 추가", key="lt_save"):
                        _lt_save(LT, LT.to_row(r, inp))
                        _lt_wl_set(_lt_wl_get() + [tk])
                        st.success("저장했어요. 📋 관심 종목 탭에서 날짜별 기록과 판정 변화를 볼 수 있어요.")
                    s2.caption("앱이 재시작되면 저장한 기록이 지워질 수 있어요 → 📋 관심 종목 탭에서 watchlist.csv를 내려받아 보관하세요.")
    with t2:
        wl = list(dict.fromkeys(_lt_wl_get() + [t for t, _ in LT.read_tickers()]))
        df = _lt_watch(LT)
        wl = list(dict.fromkeys(wl + (df["ticker"].astype(str).tolist() if len(df) else [])))
        a, b = st.columns([3, 1])
        add = a.text_input("관심 종목 추가 (쉼표로 여러 개)", value="", key="lt_add")
        if b.button("➕ 추가", key="lt_add_btn") and add.strip():
            _lt_wl_set(_lt_wl_get() + add.split(","))
            wl = list(dict.fromkeys(wl + [x.strip().upper() for x in add.split(",") if x.strip()]))
        st.caption("관심 종목: " + (", ".join(wl) if wl else "없음") + " · 주소(?wl=)에 저장되니 북마크해 두세요")
        if wl and st.button(f"🔄 관심 종목 {len(wl)}개 지금 다시 판정 (오늘 날짜로 저장)", key="lt_all"):
            types = dict(LT.read_tickers())
            prog = st.progress(0.0)
            for n, t in enumerate(wl):
                try:
                    inp = {}
                    r = LT.evaluate(_lt_fetch(t, LT.VERSION), cfg=cfg)
                    _lt_save(LT, LT.to_row(r, inp))
                except Exception as e:
                    st.caption(f"{t}: 실패 ({type(e).__name__})")
                prog.progress((n + 1) / len(wl))
            df = _lt_watch(LT)
        tab = LT.latest_table(df)
        if len(tab):
            st.dataframe(tab, hide_index=True, use_container_width=True)
            ch = tab[tab["변화"].str.contains("→")]
            for _, x in ch.iterrows():
                st.markdown(f"- 🔔 **{x['종목']}** 판정 변화: {x['변화']}")
            with st.expander("🗂️ 날짜별 기록 전체"):
                st.dataframe(df.sort_values(["ticker", "date"]), hide_index=True, use_container_width=True)
        else:
            st.info("아직 저장된 판정이 없어요. 🔎 종목 판정에서 '오늘 판정 저장'을 누르거나 위 버튼으로 한 번에 판정하세요.")
        c1, c2 = st.columns(2)
        c1.download_button("⬇️ watchlist.csv 내려받기", df.to_csv(index=False).encode("utf-8-sig"), file_name="watchlist.csv",
                           mime="text/csv", key="lt_dl", disabled=not len(df))
        up = c2.file_uploader("⬆️ 예전 watchlist.csv 불러오기 (기록 합치기)", type=["csv"], key="lt_up")
        if up is not None and st.session_state.get("lt_up_done") != up.name + str(up.size):
            try:
                old = pd.read_csv(up, encoding="utf-8-sig", dtype={"ticker": str})
                for row in old.to_dict("records"):
                    _lt_save(LT, {k: row.get(k) for k in LT.WATCH_COLS})
                st.session_state["lt_up_done"] = up.name + str(up.size)
                st.success(f"{len(old)}줄을 합쳤어요.")
            except Exception as e:
                st.error(f"불러오지 못했어요 ({type(e).__name__}).")
        st.caption("기록 보관: Streamlit Cloud는 앱이 재시작되면 서버 파일이 지워져요. 저장한 기록은 내려받아 두고, "
                   "다음에 '예전 watchlist.csv 불러오기'로 합치면 판정 변화를 비교할 수 있어요.")
    st.divider()
    st.caption("⚠️ 이 판정은 재무 지표 기반 **판단 보조**이며 **백테스트로 검증된 신호가 아닙니다.**")
    st.caption("⚠️ 등급 기준·가중치는 임의로 정한 값입니다 (longterm_config.json에서 조정). "
               "'싸다'는 과거 대비일 뿐, 실적이 나빠져서 싸진 경우도 있으니 큰 결정 전에는 최근 실적과 공시를 확인하세요.")


# ==========================================
# 1. 🪙 암호화폐 마켓
# ==========================================


# ==========================================
# 🏠 홈 · 💵 금리 국면 · 🧺 금리별 유리한 자산  (2026-12-11)
#   데이터: 미국 기준금리·국채 금리 = FRED(미 연준 세인트루이스, 키 불필요) · 자산 가격 = Yahoo Finance
#   실패하면 야후 3개월 국채(^IRX) 흐름으로 대신 추정하고 화면에 표시
# ==========================================
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
NYFED_URL = "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate={a}&endDate={b}"
_HTTP_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Accept": "text/csv,application/json,*/*"}

# 연준 기준금리(상단) 변경 내장 표 — FRED·뉴욕연은 둘 다 막혔을 때만 쓰는 마지막 대체 (1994-02 ~ 2025-12)
FED_TABLE = [
    ("1993-12-31", 3.00), ("1994-02-04", 3.25), ("1994-03-22", 3.50), ("1994-04-18", 3.75), ("1994-05-17", 4.25), ("1994-08-16", 4.75),
    ("1994-11-15", 5.50), ("1995-02-01", 6.00), ("1995-07-06", 5.75), ("1995-12-19", 5.50), ("1996-01-31", 5.25), ("1997-03-25", 5.50),
    ("1998-09-29", 5.25), ("1998-10-15", 5.00), ("1998-11-17", 4.75), ("1999-06-30", 5.00), ("1999-08-24", 5.25), ("1999-11-16", 5.50),
    ("2000-02-02", 5.75), ("2000-03-21", 6.00), ("2000-05-16", 6.50), ("2001-01-03", 6.00), ("2001-01-31", 5.50), ("2001-03-20", 5.00),
    ("2001-04-18", 4.50), ("2001-05-15", 4.00), ("2001-06-27", 3.75), ("2001-08-21", 3.50), ("2001-09-17", 3.00), ("2001-10-02", 2.50),
    ("2001-11-06", 2.00), ("2001-12-11", 1.75), ("2002-11-06", 1.25), ("2003-06-25", 1.00), ("2004-06-30", 1.25), ("2004-08-10", 1.50),
    ("2004-09-21", 1.75), ("2004-11-10", 2.00), ("2004-12-14", 2.25), ("2005-02-02", 2.50), ("2005-03-22", 2.75), ("2005-05-03", 3.00),
    ("2005-06-30", 3.25), ("2005-08-09", 3.50), ("2005-09-20", 3.75), ("2005-11-01", 4.00), ("2005-12-13", 4.25), ("2006-01-31", 4.50),
    ("2006-03-28", 4.75), ("2006-05-10", 5.00), ("2006-06-29", 5.25), ("2007-09-18", 4.75), ("2007-10-31", 4.50), ("2007-12-11", 4.25),
    ("2008-01-22", 3.50), ("2008-01-30", 3.00), ("2008-03-18", 2.25), ("2008-04-30", 2.00), ("2008-10-08", 1.50), ("2008-10-29", 1.00),
    ("2008-12-16", 0.25), ("2015-12-17", 0.50), ("2016-12-15", 0.75), ("2017-03-16", 1.00), ("2017-06-15", 1.25), ("2017-12-14", 1.50),
    ("2018-03-22", 1.75), ("2018-06-14", 2.00), ("2018-09-27", 2.25), ("2018-12-20", 2.50), ("2019-08-01", 2.25), ("2019-09-19", 2.00),
    ("2019-10-31", 1.75), ("2020-03-04", 1.25), ("2020-03-16", 0.25), ("2022-03-17", 0.50), ("2022-05-05", 1.00), ("2022-06-16", 1.75),
    ("2022-07-28", 2.50), ("2022-09-22", 3.25), ("2022-11-03", 4.00), ("2022-12-15", 4.50), ("2023-02-02", 4.75), ("2023-03-23", 5.00),
    ("2023-05-04", 5.25), ("2023-07-27", 5.50), ("2024-09-19", 5.00), ("2024-11-08", 4.75), ("2024-12-19", 4.50), ("2025-09-18", 4.25),
    ("2025-10-30", 4.00), ("2025-12-11", 3.75),
]


def _fed_table():
    return pd.Series([v for _, v in FED_TABLE], index=pd.to_datetime([d for d, _ in FED_TABLE]), dtype=float)


@st.cache_resource(show_spinner=False)
def _net_breaker():
    """서버별 '최근 연결 실패' 기록 → 막힌 서버를 화면마다 다시 기다리지 않게 (20분간 건너뜀)"""
    return {}


def _net_down(host):
    import time
    return _net_breaker().get(host, 0) > time.time()


def _net_fail(host, minutes=20):
    import time
    _net_breaker()[host] = time.time() + minutes * 60


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _fred_raw(sid, start):
    """성공했을 때만 캐시 (실패는 예외 → 캐시 안 됨 → 다음 화면에서 다시 시도)"""
    from io import StringIO
    if _net_down("fred"):
        raise ConnectionError("FRED 최근 연결 실패 → 잠시 건너뜀")
    last = None
    for _ in range(2):
        try:
            r = requests.get(FRED_URL.format(sid=sid, start=start), timeout=(3, 6), headers=_HTTP_UA)
            r.raise_for_status()
            df = pd.read_csv(StringIO(r.text))
            s = pd.to_numeric(df.iloc[:, 1], errors="coerce")
            s.index = pd.to_datetime(df.iloc[:, 0], errors="coerce")
            s = s[s.index.notna()].dropna().sort_index()
            if len(s):
                return s
            last = ValueError("빈 자료")
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e                                       # 응답이 없으면 다시 기다리지 않고 바로 대체 자료로
            break
        except Exception as e:
            last = e
    if not isinstance(last, ValueError):
        _net_fail("fred")
    raise last


def fred_series(sid, start="1990-01-01"):
    """FRED 시계열 → 날짜 index Series (실패하면 빈 Series)"""
    try:
        return _fred_raw(sid, start)
    except Exception:
        return pd.Series(dtype=float)


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _nyfed_raw(start="1994-01-01"):
    """뉴욕 연은 공식 API (키 불필요): 실효 연방기금금리 + 목표 범위(하단·상단). 실패는 캐시 안 함"""
    if _net_down("nyfed"):
        raise ConnectionError("뉴욕 연은 최근 연결 실패 → 잠시 건너뜀")
    end = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    rows = []
    a = pd.Timestamp(start)
    while a <= end:
        b = min(a + pd.DateOffset(years=8) - pd.Timedelta(days=1), end)
        try:
            r = requests.get(NYFED_URL.format(a=f"{a:%Y-%m-%d}", b=f"{b:%Y-%m-%d}"), timeout=(6, 30), headers=_HTTP_UA)
            r.raise_for_status()
        except Exception:
            _net_fail("nyfed")
            raise
        rows += r.json().get("refRates", [])
        a = b + pd.Timedelta(days=1)
    df = pd.DataFrame(rows)
    if df.empty or "effectiveDate" not in df:
        raise ValueError("뉴욕 연은 자료 없음")
    df.index = pd.to_datetime(df["effectiveDate"], errors="coerce")
    df = df[df.index.notna()].sort_index()
    out = pd.DataFrame(index=df.index)
    for c, n in (("targetRateTo", "up"), ("targetRateFrom", "lo"), ("percentRate", "effr")):
        out[n] = pd.to_numeric(df[c], errors="coerce") if c in df else float("nan")
    out = out[~out.index.duplicated(keep="last")]
    if not out["up"].notna().any():
        raise ValueError("목표 금리 열 없음")
    return out


def _fed_target():
    """연준 기준금리 상단 → (Series, 하단, 출처). FRED → 뉴욕 연은 API → 내장 표 순으로 시도"""
    old, new = fred_series("DFEDTAR"), fred_series("DFEDTARU")
    if len(new):
        s = pd.concat([old[old.index < new.index[0]], new]).sort_index()
        if not len(old):
            t = _fed_table()
            s = pd.concat([t[t.index < new.index[0]], new]).sort_index()
        low = fred_series("DFEDTARL")
        return s, (float(low.iloc[-1]) if len(low) else None), "FRED (세인트루이스 연은)"
    try:
        ny = _nyfed_raw()
        up = ny["up"].dropna()
        t = _fed_table()
        s = pd.concat([t[t.index < up.index[0]], up]).sort_index()
        lo = ny["lo"].dropna()
        return s, (float(lo.iloc[-1]) if len(lo) else None), "뉴욕 연은 공식 API (FRED 대신)"
    except Exception:
        pass
    t = _fed_table()
    return t, max(0.0, float(t.iloc[-1]) - 0.25), "내장 표 (FRED·뉴욕 연은 모두 연결 실패 · 2025-12 조정까지만 반영)"


@st.cache_data(ttl=3 * 3600, show_spinner=False)
def _yf_yield(sym):
    """FRED 국채 금리 대체: 야후 ^TNX(10년물) · 2YY=F(2년물 금리 선물)"""
    h = yf.Ticker(sym).history(period="max", auto_adjust=False)["Close"].dropna()
    if getattr(h.index, "tz", None) is not None:
        h.index = h.index.tz_localize(None)
    if not len(h):
        raise ValueError("빈 자료")
    return h[h.index >= "2000-01-01"]


def treasury_series(sid):
    s = fred_series(sid, "2000-01-01")
    if len(s):
        return s
    try:
        return _yf_yield({"DGS10": "^TNX", "DGS2": "2YY=F"}[sid])
    except Exception:
        return pd.Series(dtype=float)


def rate_cycles(s, gap_days=400):
    """금리 조정(0.05%p 이상 변화)을 같은 방향끼리 묶어 사이클로. 같은 방향이라도 400일 넘게 쉬면 새 사이클"""
    d = s.diff()
    mv = d[d.abs() >= 0.05]
    out, cur = [], None
    for dt, dv in mv.items():
        dr = 1 if dv > 0 else -1
        if cur and cur["dir"] == dr and (dt - cur["end"]).days <= gap_days:
            cur.update(end=dt, n=cur["n"] + 1, total=cur["total"] + dv, to=float(s.loc[dt]))
        else:
            if cur:
                out.append(cur)
            cur = dict(dir=dr, start=dt, end=dt, n=1, total=float(dv), frm=float(s.loc[dt] - dv), to=float(s.loc[dt]))
    if cur:
        out.append(cur)
    return out


@st.cache_data(ttl=3600, show_spinner=False)
def rate_state():
    """지금 미국 금리 국면: 인상기 / 인하기 / 동결기 + 시장 기대(2년물) + 과거 사이클"""
    s, low, src = _fed_target()
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    if len(s) >= 10:
        cyc = rate_cycles(s)
        last = cyc[-1]
        days = (today - last["end"]).days
        up = s.iloc[-1]
        mid = (up + low) / 2 if low is not None else up - 0.125
        if days <= 200:
            phase = "인하기" if last["dir"] < 0 else "인상기"
            detail = (f"{last['start']:%Y-%m}부터 {last['n']}번 {'내림' if last['dir'] < 0 else '올림'} (누적 {last['total']:+.2f}%p) · "
                      f"마지막 조정 {last['end']:%Y-%m-%d} ({days}일 전)")
        else:
            phase = "동결기"
            detail = f"마지막 조정은 {last['end']:%Y-%m-%d} {'인하' if last['dir'] < 0 else '인상'} · {days // 30}개월째 그대로"
        two = treasury_series("DGS2")
        ten = treasury_series("DGS10")
        exp, gap = None, None
        if len(two):
            gap = float(two.iloc[-1]) - mid
            exp = ("시장은 앞으로 금리 인하를 예상" if gap <= -0.30 else "시장은 앞으로 금리 인상을 예상" if gap >= 0.30
                   else "시장은 당분간 동결을 예상")
        return dict(ok=True, src=src, phase=phase, detail=detail, last_dir=last["dir"], days=days, upper=float(up), lower=low,
                    mid=mid, series=s, cycles=cyc, two=two, ten=ten, exp=exp, gap=gap, asof=s.index[-1])
    # 대체: 야후 3개월 국채(^IRX)의 6개월 변화로 추정
    try:
        irx = yf.Ticker("^IRX").history(period="2y")["Close"].dropna()
        if getattr(irx.index, "tz", None) is not None:
            irx.index = irx.index.tz_localize(None)
        ch = float(irx.iloc[-1] - irx[irx.index <= irx.index[-1] - pd.Timedelta(days=182)].iloc[-1])
        phase = "인하기" if ch <= -0.25 else "인상기" if ch >= 0.25 else "동결기"
        return dict(ok=True, src="추정 (FRED 조회 실패 → 3개월 국채 금리 6개월 변화)", phase=phase,
                    detail=f"3개월 국채 {float(irx.iloc[-1]):.2f}% · 6개월 전 대비 {ch:+.2f}%p", last_dir=(-1 if ch < 0 else 1),
                    days=None, upper=None, lower=None, mid=float(irx.iloc[-1]), series=irx, cycles=[], two=pd.Series(dtype=float),
                    ten=pd.Series(dtype=float), exp=None, gap=None, asof=irx.index[-1])
    except Exception:
        return dict(ok=False)


PHASE_ICON = {"인하기": "🟢", "인상기": "🔴", "동결기": "⏸️"}

RATE_ASSETS = [
    ("SPY", "미국 대형주 (S&P 500)", "주식"), ("QQQ", "나스닥 100 (성장·기술주)", "주식"), ("IWM", "미국 소형주", "주식"),
    ("XLF", "금융주", "주식"), ("XLE", "에너지주", "주식"), ("XLU", "유틸리티 (배당 방어주)", "주식"), ("VNQ", "리츠 (부동산)", "주식"),
    ("^KS11", "코스피", "주식"),
    ("TLT", "미국 장기채 (20년+)", "채권"), ("IEF", "미국 중기채 (7~10년)", "채권"), ("SHY", "미국 단기채 (1~3년)", "채권"),
    ("GLD", "금", "실물"), ("DBC", "원자재 (에너지·금속·농산물)", "실물"), ("UUP", "달러", "통화"), ("BTC-USD", "비트코인", "코인"),
]
RATE_WHY = {   # 흔히 설명되는 이유 (교과서적 경향 — 매번 맞는 건 아님)
    "SPY": ("돈 빌리는 비용이 줄어 기업 이익·주가에 우호적. 단, 경기침체 때문에 내리는 인하는 예외", "이익이 좋아서 올리는 초반엔 버티지만 오래 가면 부담"),
    "QQQ": ("먼 미래 이익의 현재 가치가 커져 성장주에 가장 유리", "할인율이 올라 성장주 밸류에이션이 가장 크게 눌림"),
    "IWM": ("빚이 많은 소형주가 이자 부담 감소 효과를 크게 봄", "변동금리 부채 부담이 커짐"),
    "XLF": ("예대마진이 줄어 은행 이익엔 다소 불리 (경기 회복 기대는 유리)", "대출 금리가 먼저 올라 은행 예대마진이 커짐"),
    "XLE": ("경기와 유가에 더 좌우됨", "인상은 보통 경기·물가가 뜨거울 때 → 에너지 가격 강세와 겹치기 쉬움"),
    "XLU": ("배당이 예금보다 매력적이 됨 (채권 대체재)", "예금·채권 금리가 배당 매력을 깎음"),
    "VNQ": ("대출 금리·할인율이 내려 부동산 가치에 우호적", "조달 비용 상승으로 가장 직접적으로 타격"),
    "^KS11": ("달러 약세·외국인 자금 유입이 우호적인 경우가 많음", "달러 강세·외국인 자금 유출 압력"),
    "TLT": ("금리가 내리면 남은 만기가 긴 채권일수록 가격이 크게 오름", "금리가 오르면 가격이 크게 떨어짐 (2022년 −30%대)"),
    "IEF": ("장기채보다 덜 오르지만 안정적으로 수혜", "장기채보다 덜 떨어짐"),
    "SHY": ("만기가 짧아 가격 변화 작음 (현금 대용)", "만기가 짧아 금리 오른 만큼 빨리 높은 이자로 갈아탐 — 인상기의 피난처"),
    "GLD": ("이자 안 주는 금의 상대 매력↑, 달러 약세와 겹치면 강세", "실질금리가 오르면 금의 기회비용↑"),
    "DBC": ("경기 회복 기대 시 수요 증가", "인상기는 물가가 높은 시기와 겹쳐 원자재 강세인 경우가 많음"),
    "UUP": ("미국 금리 매력이 줄어 달러 약세 경향", "미국 금리 매력이 커져 달러 강세 경향"),
    "BTC-USD": ("시중 유동성이 늘면 위험자산 선호로 강세 경향", "유동성 축소기에 크게 약세 (2022년)"),
}


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def rate_asset_prices():
    """자산별 일별 가격 (배당 재투자 반영한 수정주가, 최대 기간)"""
    out = {}
    tick = [a[0] for a in RATE_ASSETS]
    try:
        big = yf.download(tick, period="max", interval="1d", auto_adjust=True, group_by="ticker", progress=False, threads=True, timeout=60)
    except Exception:
        return out
    for t in tick:
        try:
            c = (big[t]["Close"] if isinstance(big.columns, pd.MultiIndex) else big["Close"]).dropna()
            if getattr(c.index, "tz", None) is not None:
                c.index = c.index.tz_localize(None)
            if len(c) > 250:
                out[t] = c
        except Exception:
            pass
    return out


def rate_asset_table(cycles, px, months=12):
    """사이클마다 '첫 조정일 → N개월 뒤' 자산 수익률. 자료가 있는 사이클만 (자산마다 상장 시기가 달라 표본 수가 다름)"""
    rows = []
    for c in cycles:
        st_ = c["start"]
        en = st_ + pd.DateOffset(months=months)
        row = {"방향": "인하" if c["dir"] < 0 else "인상", "시작": f"{st_:%Y-%m}", "조정": f"{c['n']}번 · {c['total']:+.2f}%p",
               "_start": st_, "_dir": c["dir"], "_done": en <= pd.Timestamp.now()}
        for t, *_ in RATE_ASSETS:
            p = px.get(t)
            if p is None or p.index[0] > st_ + pd.Timedelta(days=7):
                row[t] = np.nan
                continue
            a = p[p.index >= st_]
            b = p[p.index <= en]
            if not len(a) or not len(b) or b.index[-1] <= a.index[0]:
                row[t] = np.nan
                continue
            row[t] = (float(b.iloc[-1]) / float(a.iloc[0]) - 1) * 100
        rows.append(row)
    return pd.DataFrame(rows)


def _home_nav(label, target, key, col):
    col.button(label, key=key, use_container_width=True, on_click=lambda: st.session_state.update(nav=target))


@st.cache_data(ttl=3600, show_spinner=False)
def home_indices():
    """국내·미국 대표 지수: 전일 종가 · 전일 대비 · 52주 고점 대비 · 200일선 위/아래"""
    tick = [("^KS11", "코스피", "Asia/Seoul"), ("^KQ11", "코스닥", "Asia/Seoul"), ("^GSPC", "S&P 500", "America/New_York"),
            ("^IXIC", "나스닥", "America/New_York")]
    rows = []
    try:
        big = yf.download([t for t, *_ in tick], period="2y", interval="1d", auto_adjust=False, group_by="ticker", progress=False, timeout=30)
    except Exception:
        return rows
    for t, n, tz in tick:
        try:
            c = big[t]["Close"].dropna()
            if getattr(c.index, "tz", None) is not None:
                c.index = c.index.tz_localize(None)
            today = pd.Timestamp.now(tz=tz).normalize().tz_localize(None)
            c = c[c.index.normalize() < today]            # 전일 종가 기준
            y1 = c[c.index > c.index[-1] - pd.DateOffset(years=1)]
            ma = c.rolling(200).mean().iloc[-1]
            rows.append(dict(name=n, last=float(c.iloc[-1]), chg=(float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100,
                             dd=(float(c.iloc[-1]) / float(y1.max()) - 1) * 100, above=bool(c.iloc[-1] > ma) if np.isfinite(ma) else None,
                             asof=c.index[-1]))
        except Exception:
            pass
    return rows


PF_DEFAULT = "BTC-USD,VST,SPCX"      # 내 보유 종목 기본값 (홈 화면에서 바꾸면 주소창 ?pf= 에 저장)
PF_NAMES = {"BTC-USD": "비트코인", "VST": "비스트라", "SPCX": "스페이스X"}


def _pf_get():
    v = str(st.query_params.get("pf", PF_DEFAULT) or "")
    return [x.strip().upper() for x in v.split(",") if x.strip()]


def _pf_name(t, fallback=None):
    if t in PF_NAMES:
        return PF_NAMES[t]
    for g in SCREEN_UNIVERSE.values():
        for items in g.values():
            for tk, n in items:
                if tk == t or tk.replace("/USDT", "-USD") == t:
                    return n
    return fallback or t


@st.cache_data(ttl=3600, show_spinner=False)
def home_brief(t, ver=""):
    """보유 종목 하나의 브리핑: 가격·고점 대비 · 추세(200일선·국면·주봉) · 스윙 규칙 판정 · 차트 바닥 분석 · 가격 지표 등급(주식)"""
    LT = _lt_mod()
    crypto = t.endswith(("-USD", "-KRW"))
    b = dict(t=t, crypto=crypto, name=_pf_name(t), err=None)
    try:
        raw = _lt_fetch_px(t, ver)
        pk = LT.peak_info(raw)
        if pk:
            d = LT._drop_today(raw["ohlcv"], t)
            b.update(last=pk["last"], asof=pk["asof"], chg=(float(d["Close"].iloc[-1]) / float(d["Close"].iloc[-2]) - 1) * 100,
                     hi52=pk["hi52"], dd52=pk["dd52"], hi52_date=pk["hi52_date"], days=len(d))
        ba = LT.bottom_analysis(raw, crypto=crypto)
        if ba.get("ok"):
            b.update(bottom=ba["overall"], bottom_buy=ba["buy"],
                     bottom_tf=" · ".join(f"{ba['tf'][k]['name']} {ba['tf'][k]['stage'] if ba['tf'][k].get('ok') else '자료 부족'}" for k in ("M", "W", "D")))
    except Exception as e:
        b["err"] = f"가격 {type(e).__name__}"
    try:                                           # 스윙 엔진(오늘의 매수·종목 상세와 같은 판정)
        df, err = load_yf_cached(t, "1일")
        if df is not None and len(df) > 30:
            r = screen_row(df, "코인" if crypto else "미국", "-", t, b["name"])
            b.update(verdict=r.get("결론"), stage=r.get("단계"), phase=r.get("국면"), ma200=r.get("이백일선"),
                     wk=r.get("주봉"), r1m=r.get("수익률1M"), r3m=r.get("수익률3M"), note=r.get("비고"))
    except Exception as e:
        b["err"] = (b["err"] + " · " if b["err"] else "") + f"추세 {type(e).__name__}"
    if not crypto:                                 # 가격 지표 등급 (PER·PBR 등) — 코인은 없음
        try:
            r = LT.evaluate(_lt_fetch(t, ver))
            b.update(val=r["verdict"], val_text=r["verdict_text"], val_score=r["score"], cur=r["currency"],
                     next_check=r["next_check"], next_src=r["next_src"])
            if r.get("name") and b["name"] == t:
                b["name"] = r["name"]
        except Exception:
            pass
    return b


def _brief_line(b):
    """한 줄 요약 (앱의 판정들을 쉬운 말로 이어 붙임)"""
    parts = []
    m = str(b.get("ma200") or "")
    if m.startswith("위"):
        parts.append("200일선 위 상승 추세" + (" (선도 오르는 중)" if "↗" in m else " (선은 꺾이는 중)"))
    elif m.startswith("아래"):
        parts.append("200일선 아래 하락 추세" + (" (선도 내리는 중)" if "↘" in m else " (선은 돌아서는 중)"))
    elif b.get("days", 999) < 200:
        parts.append("상장 기간이 짧아 200일선 없음")
    if b.get("dd52") is not None:
        dd = b["dd52"]
        parts.append("52주 고점 근처" if dd > -5 else f"고점 대비 {dd:.0f}% 눌림" if dd > -20 else f"고점 대비 {dd:.0f}% 큰 하락")
    bt = str(b.get("bottom") or "")
    if bt.startswith("✅"):
        parts.append("차트 바닥 확인 — 추가 매수 검토 구간")
    elif bt.startswith("⏳"):
        parts.append("바닥 다지는 중")
    elif bt.startswith("🔻"):
        parts.append("아직 하락 중 — 추가 매수 보류")
    elif bt.startswith("↗️"):
        parts.append("바닥에서 크게 반등 — 추격 매수 주의")
    if b.get("val"):
        parts.append(f"가치 점수 {b['val']} {b['val_text'].split(' — ')[0]}")
    return " · ".join(parts) or "판정 자료 부족"


def _pf_go_detail(t, crypto):
    """브리핑 → 🌱 장기 투자 탭에서 그 종목 열기 (오늘의 매수의 _go_detail과 이름이 겹치지 않게)"""
    def f():
        if crypto:
            st.session_state.update(nav="🌱 장기 투자 (위성)", lt_mode="📋 목록에서 선택", lt_mkt="🪙 코인",
                                    lt_coin=t.split("-")[0] + "/USDT")
        else:
            st.session_state.update(nav="🌱 장기 투자 (위성)", lt_mode="⌨️ 직접 입력 (목록에 없는 종목)", lt_tk=t)
    return f


def render_portfolio_brief():
    st.markdown("#### 📌 내 보유 종목 브리핑")
    pf = _pf_get()
    with st.expander("✏️ 보유 종목 바꾸기", expanded=False):
        txt = st.text_input("티커를 쉼표로 (코인은 BTC-USD처럼 '-USD')", value=",".join(pf), key="pf_edit")
        if st.button("저장", key="pf_save"):
            v = ",".join(dict.fromkeys(x.strip().upper() for x in str(txt).split(",") if x.strip()))
            st.query_params["pf"] = v
            pf = [x for x in v.split(",") if x]
        st.caption("주소창(?pf=)에 저장돼요 — 이 주소를 북마크하면 다음에도 그대로 나와요.")
    if not pf:
        st.info("보유 종목이 없어요. 위 '보유 종목 바꾸기'에서 추가하세요.")
        return
    LT = _lt_mod()
    ver = LT.VERSION if LT else ""
    with st.spinner(f"보유 {len(pf)}종목 브리핑 만드는 중... (처음 한 번은 조금 걸려요, 이후 1시간 저장)"):
        briefs = [home_brief(t, ver) for t in pf]
    for b in briefs:
        cur = b.get("cur") or ("USD" if (b["crypto"] or not b["t"].endswith((".KS", ".KQ"))) else "KRW")
        icon = "🪙" if b["crypto"] else "🏢"
        try:
            box = st.container(border=True)
        except TypeError:                        # 아주 옛 Streamlit
            box = st.container()
        with box:
            h1, h2 = st.columns([3, 2])
            h1.markdown(f"### {icon} {b['name']} `{b['t']}`")
            if b.get("last") is not None:
                h2.metric(f"전일 종가 ({pd.Timestamp(b['asof']):%m-%d})", LT.fmt_px(b["last"], cur), f"{b['chg']:+.2f}%")
            st.markdown(f"**👉 {_brief_line(b)}**")
            c1, c2, c3, c4 = st.columns(4)
            c1.markdown("**📈 추세**  \n" + "  \n".join(x for x in (
                f"200일선: {b.get('ma200') or '-'}", f"국면: {b.get('phase') or '-'}", f"주봉: {b.get('wk') or '-'}",
                (f"1개월 {b['r1m'] * 100:+.1f}% · 3개월 {b['r3m'] * 100:+.1f}%" if b.get("r1m") is not None and b.get("r3m") is not None
                 else (f"1개월 {b['r1m'] * 100:+.1f}%" if b.get("r1m") is not None else ""))) if x))
            c2.markdown("**📍 고점**  \n" + (f"52주 고점 {LT.fmt_px(b['hi52'], cur)}  \n({pd.Timestamp(b['hi52_date']):%Y-%m-%d})  \n"
                                            f"**고점 대비 {b['dd52']:+.1f}%**" if b.get("hi52") else "-"))
            c3.markdown("**📉 차트 바닥 분석**  \n" + (f"{b.get('bottom') or '-'}  \n{b.get('bottom_tf') or ''}"))
            if b["crypto"]:
                c4.markdown("**🎯 스윙 규칙 판정**  \n" + f"{b.get('verdict') or '-'}  \n단계: {b.get('stage') or '-'}")
            else:
                c4.markdown("**🏷️ 가치 점수 · 스윙 판정**  \n"
                            + (f"{b['val']} {b['val_text']}" + (f" ({math.floor(b['val_score'])}점)" if b.get('val_score') == b.get('val_score') and b.get('val_score') is not None and b['val'] != '⚪' else "")
                               if b.get("val") else "가치 점수 없음")
                            + f"  \n스윙: {b.get('verdict') or '-'}"
                            + (f"  \n📅 다음 실적 {pd.Timestamp(b['next_check']):%Y-%m-%d}" if b.get("next_check") is not None else ""))
            notes = [x for x in (b.get("note"), (f"⚠️ 일부 자료 조회 실패 ({b['err']})" if b.get("err") else "")) if x]
            if notes:
                st.caption(" · ".join(notes))
            st.button("🔍 차트·분할 매수 구간 자세히 보기 →", key=f"pf_go_{b['t']}", on_click=_pf_go_detail(b["t"], b["crypto"]))
    st.caption("판정은 앱의 기존 기준 그대로예요 (추세·국면 = 종목 상세/오늘의 매수 엔진 · 바닥 = 장기 투자 탭 차트 바닥 분석 · "
               "가치 점수 = PER·PBR 등 5개) · 전일 종가 기준 · 매수·매도 신호로 검증된 것은 아니에요.")


def render_home():
    now = pd.Timestamp.now(tz="Asia/Seoul")
    st.title("🏠 홈")
    st.caption(f"{now:%Y-%m-%d (%a) %H:%M} 기준 · 지수와 차트는 **전일 종가** 기준 · 자세한 내용은 아래 버튼이나 왼쪽 메뉴로 이동하세요")

    # ⓪ 내 보유 종목 브리핑 (매일 가장 먼저 볼 것)
    try:
        render_portfolio_brief()
    except Exception as e:
        st.error(f"보유 종목 브리핑을 만들지 못했어요 ({type(e).__name__}: {e}).")
    st.divider()

    # ① 시장 한눈에
    st.markdown("#### 📊 시장 한눈에")
    with st.spinner("지수 불러오는 중..."):
        idx = home_indices()
    if idx:
        cols = st.columns(len(idx))
        for col, r in zip(cols, idx):
            col.metric(f"{r['name']} ({r['asof']:%m-%d})", f"{r['last']:,.2f}", f"{r['chg']:+.2f}%")
            col.caption(f"52주 고점 대비 {r['dd']:+.1f}% · 200일선 {'위 ✅' if r['above'] else '아래 ⚠️' if r['above'] is not None else '-'}")
    else:
        st.caption("지수를 불러오지 못했어요.")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("USD/KRW 환율", f"₩{KRW_RATE:,.0f}")
    v = get_vix()[0]
    if isinstance(v, (int, float)):
        lab = next((lb for hi, lb, _ in VIX_BANDS if v < hi), "")
        c2.metric("VIX 공포 지수", f"{v:.1f}", lab, delta_color="off")
    else:
        c2.metric("VIX 공포 지수", "N/A")
    t10 = get_us10y()[0]
    c3.metric("미국 10년물 금리", f"{t10:.2f}%" if isinstance(t10, (int, float)) else "N/A")
    fg = get_crypto_fng()
    c4.metric("🪙 코인 공포·탐욕", f"{fg[0]}" if fg else "N/A", _fng_label(fg[0]) if fg else None, delta_color="off")

    # ② 금리 국면
    st.markdown("#### 💵 미국 금리 국면")
    with st.spinner("기준금리 불러오는 중..."):
        rs = rate_state()
    if rs.get("ok"):
        box = {"인하기": st.success, "인상기": st.error, "동결기": st.info}[rs["phase"]]
        box(f"**{PHASE_ICON[rs['phase']]} 지금은 {rs['phase']}**"
            + (f" · 기준금리 {rs['lower']:.2f}~{rs['upper']:.2f}%" if rs.get("lower") is not None else "")
            + f"  \n{rs['detail']}" + (f"  \n{rs['exp']} (2년물 국채 − 기준금리 {rs['gap']:+.2f}%p)" if rs.get("exp") else ""))
    else:
        st.caption("금리 자료를 불러오지 못했어요.")

    # ③ 내 매매
    st.markdown("#### 🟢 스윙 매매")
    hold = [x for x in str(st.query_params.get("hold", "")).split(",") if x]
    frames = [pd.DataFrame(st.session_state[f"easy_rows_{mk}"]) for mk in SCREEN_UNIVERSE if st.session_state.get(f"easy_rows_{mk}")]
    m1, m2, m3 = st.columns(3)
    m1.metric("스윙 보유 종목", f"{len(hold)}개", ", ".join(hold[:3]) if hold else "없음", delta_color="off")
    if frames:
        allr = pd.concat(frames, ignore_index=True)
        n_buy = int(((allr.get("_kind", pd.Series(dtype=str)).astype(str) == "BUY")
                     & (pd.to_numeric(allr.get("_tranche", pd.Series(dtype=float)), errors="coerce") == 1)).sum()) if "_kind" in allr else 0
        m2.metric("오늘 1차 매수 신호", f"{n_buy}개", f"훑은 시각 {st.session_state.get('easy_scan_time', '-')}", delta_color="off")
    else:
        m2.metric("오늘 1차 매수 신호", "아직 안 훑음", "🟢 오늘의 매수에서 '전체 시장 훑기'", delta_color="off")
    m3.metric("남은 자리", f"{max(0, 3 - len(hold))}개", "최대 3종목", delta_color="off")

    # ④ 바닥 흔적 상위 (오늘 이미 찾아 본 경우만 — 무거운 조회라 홈에서 새로 돌리지 않음)
    if st.session_state.get("today_bottom_on"):
        try:
            LT = _lt_mod()
            rows, *_ = _lt_bottom_rank(_lt_universe(), LT.VERSION)
            cand = sorted([r for r in rows if not r["_skip"]], key=lambda r: (-r["✅ 개수"], -r["_lvl"]))[:3]
            if cand:
                st.markdown("#### 📉 바닥 흔적이 좋은 종목 TOP 3")
                st.dataframe(pd.DataFrame([{"종목": r["종목"], "✅": r["✅ 개수"], "바닥 판정": r["바닥 판정"],
                                            "고점 대비": r.get("고점 대비", "-")} for r in cand]), hide_index=True, use_container_width=True)
        except Exception:
            pass

    # ⑤ 바로 가기
    st.markdown("#### 🧭 바로 가기")
    b = st.columns(3)
    _home_nav("🟢 스윙 매매", "🟢 스윙 매매", "home_go_today", b[0])
    _home_nav("🌱 장기 투자", "🌱 장기 투자 (위성)", "home_go_lt", b[1])
    _home_nav("🌍 시장·금리", "🌍 시장·금리", "home_go_macro", b[2])


def render_rate():
    _title("💵 미국 금리 국면")
    st.caption("미국 기준금리(연준)가 지금 **오르는 중(인상기) · 내리는 중(인하기) · 멈춘 상태(동결기)** 인지 보여 줘요. "
               "판정: 마지막 조정 후 200일 안이면 그 방향의 사이클 진행 중, 넘으면 동결기 · 같은 방향 조정이 400일 안에 이어지면 한 사이클로 봐요.")
    with st.spinner("기준금리·국채 금리 불러오는 중 (FRED → 뉴욕 연은 순서로 시도)..."):
        rs = rate_state()
    if not rs.get("ok"):
        st.error("금리 자료를 불러오지 못했어요. 잠시 뒤 다시 시도하세요.")
        return
    box = {"인하기": st.success, "인상기": st.error, "동결기": st.info}[rs["phase"]]
    box(f"### {PHASE_ICON[rs['phase']]} 지금은 {rs['phase']}\n{rs['detail']}")
    c1, c2, c3 = st.columns(3)
    if rs.get("lower") is not None:
        c1.metric("기준금리 (범위)", f"{rs['lower']:.2f} ~ {rs['upper']:.2f}%")
    else:
        c1.metric("3개월 국채 금리", f"{rs['mid']:.2f}%")
    if len(rs["two"]):
        c2.metric("2년물 국채", f"{float(rs['two'].iloc[-1]):.2f}%", f"기준금리 대비 {rs['gap']:+.2f}%p", delta_color="off")
    if len(rs["ten"]) and len(rs["two"]):
        sp = float(rs["ten"].iloc[-1]) - float(rs["two"].iloc[-1])
        c3.metric("10년물 − 2년물", f"{sp:+.2f}%p", "장단기 역전 (경기 둔화 신호로 자주 해석)" if sp < 0 else "정상 (장기 금리가 더 높음)",
                  delta_color="off")
    if rs.get("exp"):
        st.markdown(f"**📡 시장 기대:** {rs['exp']} — 2년물 국채 금리는 앞으로 2년간 기준금리 예상치를 반영해서, "
                    "기준금리보다 0.3%p 넘게 낮으면 '인하 예상', 높으면 '인상 예상'으로 봐요.")
    st.caption(f"출처: {rs['src']} · 기준일 {pd.Timestamp(rs['asof']):%Y-%m-%d}")
    if str(rs.get("src", "")).startswith("내장"):
        st.warning("⚠️ 지금 FRED·뉴욕 연은 서버에 연결되지 않아 앱에 내장된 표(2025-12 조정까지)로 계산했어요. "
                   "그 뒤 연준이 금리를 바꿨다면 국면 판정이 틀릴 수 있어요 — 잠시 뒤 새로고침하면 다시 연결을 시도해요.")

    s = rs["series"]
    s2 = s[s.index >= "2000-01-01"]
    fig = go.Figure()
    for c in rs["cycles"]:
        if c["end"] < pd.Timestamp("2000-01-01"):
            continue
        fig.add_vrect(x0=c["start"], x1=c["end"], fillcolor=("rgba(47,158,68,0.13)" if c["dir"] < 0 else "rgba(224,49,49,0.12)"), line_width=0)
    fig.add_trace(go.Scatter(x=s2.index, y=s2.values, mode="lines", line=dict(shape="hv", color="#1c7ed6", width=2), name="기준금리 (상단)"))
    if len(rs["two"]):
        fig.add_trace(go.Scatter(x=rs["two"].index, y=rs["two"].values, mode="lines", line=dict(color="#f08c00", width=1), name="2년물 국채"))
    if len(rs["ten"]):
        fig.add_trace(go.Scatter(x=rs["ten"].index, y=rs["ten"].values, mode="lines", line=dict(color="#868e96", width=1), name="10년물 국채"))
    fig.update_layout(height=430, margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=1.08), yaxis_title="%")
    st.plotly_chart(fig, use_container_width=True)
    st.caption("빨간 배경 = 인상 사이클 · 초록 배경 = 인하 사이클 (첫 조정 ~ 마지막 조정)")

    if rs["cycles"]:
        rows = [{"방향": "🔺 인상" if c["dir"] > 0 else "🔻 인하", "시작": f"{c['start']:%Y-%m-%d}", "마지막 조정": f"{c['end']:%Y-%m-%d}",
                 "횟수": c["n"], "금리": f"{c['frm']:.2f}% → {c['to']:.2f}%", "누적": f"{c['total']:+.2f}%p",
                 "기간": f"{max(1, round((c['end'] - c['start']).days / 30))}개월"} for c in reversed(rs["cycles"]) if c["end"].year >= 1990]
        st.markdown("#### 📜 지난 금리 사이클")
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    _home_nav("🧺 이 국면에 유리했던 자산 보기 →", "🧺 금리별 유리한 자산", "rate_go_assets", st)


def render_rate_assets():
    _title("🧺 금리 국면별 유리한 자산")
    st.caption("과거 미국 금리 **인상·인하가 시작된 뒤 12개월** 동안 자산별로 실제 얼마나 올랐는지 보여 줘요 (배당 포함 수정주가 기준). "
               "아래에 교과서적인 이유도 함께 적었어요.")
    with st.spinner("금리 사이클과 자산 가격 불러오는 중... (처음 한 번은 1분 정도)"):
        rs = rate_state()
        px = rate_asset_prices()
    if not rs.get("ok") or not rs.get("cycles"):
        st.error("금리 사이클 자료를 불러오지 못했어요. 잠시 뒤 다시 시도하세요.")
        return
    if not px:
        st.error("자산 가격을 불러오지 못했어요.")
        return
    if str(rs.get("src", "")).startswith("내장"):
        st.caption("ℹ️ FRED·뉴욕 연은 연결이 안 돼서 앱에 내장된 과거 금리 조정 표로 사이클을 계산했어요 (과거 사이클 결과는 같아요).")
    months = st.radio("기간", [6, 12, 24], index=1, horizontal=True, format_func=lambda m: f"첫 조정 후 {m}개월", key="ra_months")
    tab = rate_asset_table([c for c in rs["cycles"] if c["start"].year >= 1994], px, months)
    if tab.empty:
        st.info("계산할 사이클이 없어요.")
        return
    name = {t: n for t, n, _ in RATE_ASSETS}
    ph = rs["phase"]
    st.info(f"**지금은 {PHASE_ICON[ph]} {ph}**"
            + (" — 아래 '인하기' 표를 먼저 보세요" if ph == "인하기" else " — 아래 '인상기' 표를 먼저 보세요" if ph == "인상기" else
               f" — 직전 사이클은 {'인하' if (rs.get('last_dir') or 0) < 0 else '인상'}였어요. "
               f"다음 방향은 시장 기대({rs.get('exp') or '확인 불가'})를 보고 해당 표를 참고하세요"))

    def summary(dr):
        sub = tab[(tab["_dir"] == dr) & tab["_done"]]
        rows = []
        for t, n, kind in RATE_ASSETS:
            v = sub[t].dropna()
            if len(v) < 2:
                continue
            rows.append({"자산": n, "종류": kind, "평균": v.mean(), "중간값": v.median(), "오른 횟수": f"{int((v > 0).sum())}/{len(v)}",
                         "가장 나빴던 때": v.min(), "왜 (흔히 하는 설명)": RATE_WHY.get(t, ("", ""))[0 if dr < 0 else 1], "_t": t})
        d = pd.DataFrame(rows)
        return d.sort_values("중간값", ascending=False) if len(d) else d

    for dr, title in ((-1, "🟢 인하기"), (1, "🔴 인상기")):
        d = summary(dr)
        n_cyc = int(((tab["_dir"] == dr) & tab["_done"]).sum())
        st.markdown(f"#### {title} — 첫 조정 후 {months}개월 수익률 (지난 사이클 {n_cyc}번)")
        if d.empty:
            st.caption("자료가 부족해요.")
            continue
        top = d.head(3)["자산"].tolist()
        st.markdown(f"중간값 기준 상위: **{' · '.join(top)}**")
        show = d.drop(columns=["_t"]).copy()
        for c in ("평균", "중간값", "가장 나빴던 때"):
            show[c] = show[c].map(lambda x: f"{x:+.1f}%")
        st.dataframe(show, hide_index=True, use_container_width=True)

    with st.expander("🔍 사이클별 자세히 (같은 인하기라도 결과가 크게 달라요)"):
        det = tab.copy()
        det["상태"] = np.where(det["_done"], "", f"진행 중 ({months}개월 안 됨)")
        cols = ["방향", "시작", "조정", "상태"] + [t for t, *_ in RATE_ASSETS]
        det = det[cols].rename(columns=name)
        for c in name.values():
            det[c] = det[c].map(lambda x: "-" if pd.isna(x) else f"{x:+.0f}%")
        st.dataframe(det.iloc[::-1], hide_index=True, use_container_width=True)
    st.warning("⚠️ 꼭 알아 둘 점\n"
               "- **인하 이유가 중요해요.** 경기침체 때문에 급히 내린 인하(2001년, 2007~08년, 2020년)에는 주식이 크게 빠졌고, "
               "경기 둔화를 막으려는 '보험성' 인하(1995년, 2019년 등)에는 주식이 올랐어요. 위 평균에는 둘이 섞여 있어요.\n"
               "- **표본이 적어요.** 1994년 이후 인상·인하 사이클은 각각 몇 번뿐이고, 자산마다 상장 시기가 달라 표본 수도 달라요 ('오른 횟수' 참고).\n"
               "- **시장은 미리 움직여요.** 금리 방향이 뉴스에 나올 때쯤이면 상당 부분 가격에 반영돼 있는 경우가 많아요.\n"
               "- 과거 경향일 뿐 다음 사이클도 같으리라는 보장은 없어요. 한 자산에 몰지 말고 나눠 담는 참고로 쓰세요.")



# ==========================================
# 묶음 탭 요약 (🟢 스윙 매매 · 🌍 시장·금리) — 맨 위에 핵심만, 근거는 아래 하위 탭에서
# ==========================================
FNG_KO = {"Extreme Fear": "😱 극단적 공포", "Fear": "😨 공포", "Neutral": "😐 중립", "Greed": "🙂 탐욕", "Extreme Greed": "🤑 극단적 탐욕"}


def _swing_top():
    st.title("🟢 스윙 매매")
    st.caption("며칠~몇 주 보유하는 단기 매매예요. 위에는 **오늘 할 일**만, 아래 버튼에서 목록과 종목별 근거를 봐요.")
    hold = [x for x in str(st.query_params.get("hold", "")).split(",") if x]
    frames = [pd.DataFrame(st.session_state[f"easy_rows_{mk}"]) for mk in SCREEN_UNIVERSE if st.session_state.get(f"easy_rows_{mk}")]
    c1, c2, c3 = st.columns(3)
    slots = max(0, 3 - len(hold))
    c2.metric("보유 / 최대", f"{len(hold)} / 3종목", f"남은 자리 {slots}개", delta_color="off")
    if not frames:
        c1.metric("오늘 1차 매수 신호", "아직 안 봄")
        c3.metric("살 수 있는 종목", "-")
        st.info("👉 아직 오늘 후보를 안 봤어요. 아래 **📋 오늘의 매수 목록**에서 **🔄 전체 시장 훑기**를 누르세요 (장 마감 뒤에 보는 게 정확해요).")
        return
    allr = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["티커"], keep="last")
    sig = allr[(allr.get("_kind", pd.Series("", index=allr.index)).astype(str) == "BUY")
               & (pd.to_numeric(allr.get("_tranche", pd.Series(np.nan, index=allr.index)), errors="coerce") == 1)] if len(allr) else allr
    held_sec = set()
    for t in hold:
        m = allr[allr["티커"] == t]
        if len(m) and "섹터" in m:
            held_sec.add(str(m["섹터"].iloc[0]))
    ok = sig[~sig["티커"].isin(hold) & ~sig.get("섹터", pd.Series("", index=sig.index)).astype(str).isin(held_sec)] if len(sig) else sig
    c1.metric("오늘 1차 매수 신호", f"{len(sig)}개", f"훑은 시각 {st.session_state.get('easy_scan_time', '-')}", delta_color="off")
    c3.metric("살 수 있는 종목", f"{min(len(ok), slots) if slots else 0}개", "보유·같은 섹터 제외", delta_color="off")
    if slots == 0:
        st.info("👉 이미 3종목을 보유 중이라 새로 사지 않아요. 보유 종목의 손절·본전 이동만 챙기세요.")
    elif len(ok):
        names = ", ".join(f"{r['종목']}" for _, r in ok.head(5).iterrows())
        st.success(f"👉 **오늘 살 수 있는 종목: {names}**  \n내일 장 시작 때 시가로 주문(신호 종가 +3%까지만) → 체결되면 바로 손절 주문. "
                   "손절가·주문 상한은 아래 목록에 있어요.")
    else:
        st.info("👉 오늘은 새로 살 종목이 없어요. **기다리는 것도 규칙**이에요.")


def _macro_top():
    st.title("🌍 시장·금리")
    st.caption("주식시장 분위기와 미국 금리 흐름을 한 번에 봐요. 위에는 **결론만**, 아래 버튼에서 판정 근거와 과거 자료를 봐요. "
               "모두 참고용이에요.")
    with st.spinner("시장·금리 자료 불러오는 중... (처음 한 번 1~2분, 이후 몇 시간 저장)"):
        try:
            res = {mk: rg_analyze(mk, RG_VERSION) for mk in RG_MARKETS}
        except Exception:
            res = {}
        rs = rate_state()
    cols = st.columns(len(RG_MARKETS) + 1)
    states = []
    for c, mk in zip(cols, RG_MARKETS):
        r = res.get(mk)
        if not r:
            c.metric(mk, "자료 없음")
            continue
        b = r["b"]
        k = b["state"].dropna().iloc[-1]
        lab = RG_STATE[k][0]
        states.append(f"{mk.split(' ', 1)[1]} {lab}")
        c.metric(mk, lab, f"1년 고점 대비 {b['dd52'].iloc[-1] * 100:.0f}%", delta_color="off")
    if rs.get("ok"):
        cols[-1].metric("💵 미국 금리", f"{PHASE_ICON[rs['phase']]} {rs['phase']}",
                        (rs.get("exp") or "").replace("시장은 앞으로 ", "시장 예상: ").replace("시장은 ", "시장 예상: "), delta_color="off")
    # 한 줄 결론 (쉬운 말)
    lines = []
    if states:
        lines.append("주식시장: " + " · ".join(states))
    if rs.get("ok"):
        lines.append(f"금리: {rs['phase']}" + (f" ({rs['exp']})" if rs.get("exp") else ""))
    # 이 금리 국면에 과거 강했던 자산 TOP 3 (자료가 이미 있으면)
    try:
        if rs.get("ok") and rs.get("cycles"):
            px = rate_asset_prices()
            dr = -1 if rs["phase"] == "인하기" else 1 if rs["phase"] == "인상기" else (rs.get("last_dir") or -1)
            tab = rate_asset_table([c for c in rs["cycles"] if c["start"].year >= 1994], px, 12)
            sub = tab[(tab["_dir"] == dr) & tab["_done"]]
            name = {t: n for t, n, _ in RATE_ASSETS}
            med = {t: sub[t].dropna().median() for t, *_ in RATE_ASSETS if t in sub and sub[t].dropna().size >= 2}
            top = sorted(med.items(), key=lambda x: -x[1])[:3]
            if top:
                lines.append(f"과거 {'인하' if dr < 0 else '인상'} 시작 후 1년간 강했던 자산: "
                             + ", ".join(f"{name[t]} ({v:+.0f}%)" for t, v in top))
    except Exception:
        pass
    if lines:
        st.info("👉 " + "  \n👉 ".join(lines))


def render_group_top(nav):
    if nav == "🟢 스윙 매매":
        _swing_top()
    elif nav == "🌍 시장·금리":
        _macro_top()
    st.markdown("**🔎 자세히 보기**")



if nav in SUBNAV:
    with GROUP_TOP:
        try:
            render_group_top(nav)
        except Exception as e:
            st.caption(f"요약을 만들지 못했어요 ({type(e).__name__}: {e}).")

if market_choice == "🪙 암호화폐 (Crypto)":
    st.title("🪙 암호화폐 현물 퀀트 봇")

    btc_d, fng = BTC_DOM, FNG   # 수치는 사이드바에 고정 표시, 이 탭에서는 해석만 제공
    if btc_d is None: st.info("ℹ️ 도미넌스 조회에 실패해 이 지표는 생략하고 기본 기술 지표로만 분석합니다.")
    elif btc_d > 55.0: st.warning("⚠️ **[수급 경고]** 도미넌스가 매우 높습니다. 알트코인 수급 이탈에 주의하세요.")
    elif btc_d < 45.0: st.success("🔥 **[알트 시즌]** 도미넌스가 낮아 알트코인으로 자금이 순환될 확률이 높습니다.")
    else: st.info("⚖️ 도미넌스 중립 구간입니다. 개별 차트에 집중하세요.")

    crypto_tabs = [t for items in SCREEN_UNIVERSE["🪙 코인"].values() for t, _ in items] + ["직접 검색"]
    selected_crypto = st.radio("관심 심볼", crypto_tabs, horizontal=True)
    target_symbol = st.text_input("심볼 커스텀 입력", value="DOGE/USDT").upper() if selected_crypto == "직접 검색" else selected_crypto.split(" ")[0]

    c1, c2 = st.columns([1.3, 2])
    with c2:
        selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="c_tf")
        show_hist = st.checkbox("과거 국면 표시 (검증용)", key="c_hist")

    df, source, err = load_crypto(target_symbol, selected_tf)
    if df.empty:
        st.error(f"데이터 로드 실패 → {err}")
    else:
        htf_df = load_htf_safe(lambda tf: load_crypto(target_symbol, tf), UPPER_TF.get(selected_tf))
        render_dashboard_safe(df, c1, c2, show_hist, rate_text=KRW_RATE, rate_chart=1.0,
                              captions=(f"데이터 소스: {source} · 환율: {KRW_SRC}",), tf_label=selected_tf, htf=htf_df,
                              macro={"fng": fng["value"] if fng else None}, qty_dec=CRYPTO_QTY_DEC,
                              premium=upbit_premium(target_symbol) if selected_tf == "1일" else None, long_mode=True)

# ==========================================
# 2. 📈 국내 주식 (KOSPI) 마켓
# ==========================================
elif market_choice == "📈 국내 주식 (KOSPI)":
    st.title("📈 KOSPI 주도주 현물 매수 봇")

    kospi_sectors = tab_groups("🇰🇷 국내 (KOSPI)")      # 스크리너와 같은 목록 (SCREEN_UNIVERSE)

    vols = get_sector_volumes(kospi_sectors)
    if sum(vols.values()) > 0:
        try:
            fig_pie = go.Figure(data=[go.Pie(labels=list(vols.keys()), values=list(vols.values()), hole=.4)])
            fig_pie.update_layout(title="국내 시장 섹터별 자금 유입(거래대금) 현황", height=300, margin=dict(t=30, b=0, l=0, r=0))
            st.plotly_chart(fig_pie, width="stretch")
        except Exception:
            st.caption("섹터 차트를 그리지 못해 생략합니다.")
    else:
        st.caption("섹터별 거래대금 조회에 실패해 이 차트는 생략합니다.")

    kospi_sectors = tab_groups("🇰🇷 국내 (KOSPI)", full=True)      # 고르는 칸은 코스피200·S&P500까지
    sel_sec = st.selectbox("📂 시장 주도 섹터", list(kospi_sectors.keys()))
    sel_tick = pick_stock(f"🏆 {sel_sec} 종목", kospi_sectors[sel_sec]).split(" ")[0]

    c1, c2 = st.columns([1.3, 2])
    with c2:
        selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="s_tf")
        show_hist = st.checkbox("과거 국면 표시 (검증용)", key="s_hist")

    df, err = load_yf_cached(sel_tick, selected_tf)
    if df.empty:
        st.error(f"데이터 로드 실패 → {err}")
    else:
        htf_df = load_htf_safe(lambda tf: load_yf_cached(sel_tick, tf), UPPER_TF.get(selected_tf))
        render_dashboard_safe(df, c1, c2, show_hist, rate_text=1.0, rate_chart=1.0, tf_label=selected_tf, htf=htf_df)

# ==========================================
# 3. 🦅 미국 주식 (US Stock)
# ==========================================
elif market_choice == "🦅 미국 주식 (US Stock)":
    st.title("🦅 미국 주식 주도주 퀀트 봇")

    us_sectors = tab_groups("🇺🇸 미국", etf=False)      # 스크리너와 같은 목록 (ETF 그룹은 ETF 탭에)

    vols = get_sector_volumes(us_sectors)
    if sum(vols.values()) > 0:
        try:
            fig_pie = go.Figure(data=[go.Pie(labels=list(vols.keys()), values=list(vols.values()), hole=.4)])
            fig_pie.update_layout(title="미국 시장 섹터별 자금 유입(거래대금) 현황", height=300, margin=dict(t=30, b=0, l=0, r=0))
            st.plotly_chart(fig_pie, width="stretch")
        except Exception:
            st.caption("섹터 차트를 그리지 못해 생략합니다.")
    else:
        st.caption("섹터별 거래대금 조회에 실패해 이 차트는 생략합니다.")

    us_sectors = tab_groups("🇺🇸 미국", etf=False, full=True)      # 고르는 칸은 코스피200·S&P500까지
    sel_sec = st.selectbox("📂 미국 주도 섹터", list(us_sectors.keys()))
    sel_tick = pick_stock(f"🏆 {sel_sec} 종목", us_sectors[sel_sec]).split(" ")[0]

    c1, c2 = st.columns([1.3, 2])
    with c2:
        selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="us_tf")
        show_hist = st.checkbox("과거 국면 표시 (검증용)", key="us_hist")

    df, err = load_yf_cached(sel_tick, selected_tf)
    if df.empty:
        st.error(f"데이터 로드 실패 → {err}")
    else:
        htf_df = load_htf_safe(lambda tf: load_yf_cached(sel_tick, tf), UPPER_TF.get(selected_tf))
        render_dashboard_safe(df, c1, c2, show_hist, rate_text=KRW_RATE, rate_chart=KRW_RATE,
                              captions=(f"환율 적용: 1 USD = {KRW_RATE:,.0f} KRW ({KRW_SRC})",),
                              tf_label=selected_tf, htf=htf_df, qty_dec=US_QTY_DEC)

# ==========================================
# 4. 📊 미국 ETF (US ETF)
# ==========================================
elif market_choice == "📊 미국 ETF (US ETF)":
    st.title("📊 미국 ETF 퀀트 봇")

    etf_groups = tab_groups("🇺🇸 미국", etf=True)       # 스크리너와 같은 목록 (SCREEN_UNIVERSE의 ETF 그룹)

    sel_grp = st.selectbox("📂 ETF 카테고리", list(etf_groups.keys()))
    sel_tick = st.radio(f"🏆 {sel_grp}", etf_groups[sel_grp], horizontal=True).split(" ")[0]
    if "채권" in sel_grp and sel_tick in ("TLT", "IEF"):
        st.caption("ℹ️ 채권 ETF는 금리와 반대로 움직입니다. 수급 기반 국면 판별의 해석이 주식과 다를 수 있으니 참고용으로만 보세요.")
    if "레버리지" in sel_grp:
        st.warning("⚠️ 레버리지 ETF는 하루 변동의 3배로 움직이고, 횡보장에서는 가치가 깎입니다(변동성 손실). 단기·소액으로만 다루세요.")

    c1, c2 = st.columns([1.3, 2])
    with c2:
        selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="etf_tf")
        show_hist = st.checkbox("과거 국면 표시 (검증용)", key="etf_hist")

    df, err = load_yf_cached(sel_tick, selected_tf)
    if df.empty:
        st.error(f"데이터 로드 실패 → {err}")
    else:
        htf_df = load_htf_safe(lambda tf: load_yf_cached(sel_tick, tf), UPPER_TF.get(selected_tf))
        render_dashboard_safe(df, c1, c2, show_hist, rate_text=KRW_RATE, rate_chart=KRW_RATE,
                              captions=(f"환율 적용: 1 USD = {KRW_RATE:,.0f} KRW ({KRW_SRC})",),
                              tf_label=selected_tf, htf=htf_df, qty_dec=US_QTY_DEC)

# ==========================================
# 5. 🥇 금·은 원자재 (Commodities)
# ==========================================
elif market_choice == "🥇 금·은 원자재 (Commodities)":
    st.title("🥇 금/은 안전자산 현물 봇")

    com_tick = st.radio("원자재 선택", ["GC=F (금 Gold)", "SI=F (은 Silver)"], horizontal=True).split(" ")[0]

    c1, c2 = st.columns([1.3, 2])
    with c2:
        selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="com_tf")
        show_hist = st.checkbox("과거 국면 표시 (검증용)", key="com_hist")

    df, err = load_yf_cached(com_tick, selected_tf)
    if df.empty:
        st.error(f"데이터 로드 실패 → {err}")
    else:
        htf_df = load_htf_safe(lambda tf: load_yf_cached(com_tick, tf), UPPER_TF.get(selected_tf))
        render_dashboard_safe(df, c1, c2, show_hist, rate_text=KRW_RATE, rate_chart=KRW_RATE, is_commodity=True,
                              captions=(f"환율 적용: 1 USD = {KRW_RATE:,.0f} KRW ({KRW_SRC}) · 온스당",),
                              tf_label=selected_tf, htf=htf_df)

# ==========================================
# 6. 🔎 스크리너 (한눈에 보기 → 후보 선별 → 심층 분석)
# ==========================================
elif market_choice == "🔎 스크리너 (Screener)":
    st.title("🔎 섹터·종목 스크리너")
    st.caption("① 섹터 흐름을 한눈에 보고 → ② 매집이 유효한 후보만 추린 뒤 → ③ 기존 대시보드로 심층 분석합니다. "
               "판정은 다른 탭과 같은 엔진(일봉)을 쓰며, 상위 프레임(MTF) 필터는 ③ 심층 분석에서 확인합니다.")

    mk_all = list(SCREEN_UNIVERSE.keys())
    n_all = {m: sum(len(v) for v in SCREEN_UNIVERSE[m].values()) for m in mk_all}
    s1, s2 = st.columns([3, 1])
    with s1:
        markets = st.multiselect("스캔할 시장", mk_all, default=mk_all, format_func=lambda m: f"{m} ({n_all[m]}종목)")
    with s2:
        st.write("")
        run = st.button("🔄 스캔 시작", type="primary")
    st.caption("결과는 1시간 동안 저장됩니다. 처음 스캔은 1~2분 걸릴 수 있습니다.")

    if "scan_rows" not in st.session_state:
        st.session_state["scan_rows"], st.session_state["scan_markets"] = None, []
    if run and markets:
        rows = []
        prog = st.progress(0.0, text="스캔 준비 중...")
        for i, m in enumerate(markets):
            prog.progress(i / len(markets), text=f"{m} 스캔 중... ({i + 1}/{len(markets)})")
            try:
                rows += scan_market(m)
            except Exception as e:
                st.warning(f"{m} 스캔 실패 ({type(e).__name__}) — 나머지 시장은 계속 진행합니다.")
        prog.progress(1.0, text="스캔 완료")
        st.session_state["scan_rows"], st.session_state["scan_markets"] = rows, markets
        st.session_state["scan_time"] = pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y-%m-%d %H:%M")

    rows = st.session_state.get("scan_rows")
    if not rows:
        st.info("시장을 고르고 **🔄 스캔 시작**을 누르세요.")
    else:
        res = pd.DataFrame(rows)
        for col in ("결론", "국면", "국면점수", "매집점수", "진바닥3박자", "현재가", "돌파완료", "트리거까지", "다음차수", "손절선까지",
                    "여력위험비", "레인지위치", "수요구간", "보조필터", "이백일선", "수익률1M", "수익률3M", "거래대금", "비고",
                    "주봉", "거래대금증가", "CMF", "오십일선거리", "이백일선위", "등급", "빠진조건", "_chk", "_kind", "_tranche", "기준봉"):
            if col not in res.columns:
                res[col] = None
        res["_ord"] = res["단계"].map({s: i for i, s in enumerate(STAGE_ORDER)}).fillna(99)
        bad = res[res["단계"] == "⚠️ 데이터 오류"]
        st.caption(f"스캔 시각 {st.session_state.get('scan_time', '')} · {len(res)}종목 중 {len(res) - len(bad)}종목 판정"
                   + (f" · 데이터 오류 {len(bad)}종목 (맨 아래 전체 결과에서 확인)" if len(bad) else ""))

        ov = sector_overview(res)
        res = finalize_grades(res, ov)
        try:
            with st.spinner("후보 종목의 실적 일정을 확인하는 중..."):
                res = apply_earnings(res)
        except Exception:
            pass
        basis = res["기준봉"].dropna().astype(str)
        if len(basis):
            st.caption("🕒 판정 기준 봉: " + " / ".join(f"{k} ({v}종목)" for k, v in basis.value_counts().head(3).items()))

        # ---------- 🅰️ 등급 보드 ----------
        st.subheader("🅰️ 등급 보드" + ("" if GRADE_ACTIVE else " (참고용 · 검증 중)"))
        if not GRADE_ACTIVE:
            st.caption("과거 검증(43종목·2019~2026)에서 A급이 B급보다 성과가 나빠, 등급은 지금 매수 판단에 쓰지 않고 참고로만 보여줍니다. "
                       "실제 매수 여부는 '결론' 열(🟢 매수 실행)을 따르세요.")
        live_buy = res[res["_kind"].astype(str).eq("BUY") | res["결론"].astype(str).str.contains("A급|B급|C급")]
        a_b = live_buy[live_buy["등급"] == "A"]
        b_b = live_buy[live_buy["등급"] == "B"]
        c_b = live_buy[live_buy["등급"] == "C"]
        if a_b.empty:
            st.info("오늘 A급 신호는 없습니다. (A급 = 위치·순서·주봉 통과 + 나머지 조건 실패 1개 이하)"
                    + ("" if GRADE_ACTIVE else " 매수 신호 자체는 아래 ② 후보의 🟢 결론을 보세요."))
        else:
            for _, r_ in a_b.sort_values("_ord").iterrows():
                with st.container(border=True):
                    st.markdown(f"**{r_['종목']} ({r_['티커']})** · {r_['섹터']} · {r_['결론']} · {r_['단계']}")
                    rp = r_.get("레인지위치")
                    rp_txt = "-" if rp is None or not np.isfinite(rp) else f"{rp * 100:.0f}%"
                    st.caption(f"현재가 {_fmt_px(r_['현재가'], r_['시장'])} · 손절선까지 {_fmt_pct(r_['손절선까지'])} · "
                               f"레인지 {rp_txt} · 주봉 {r_.get('주봉', '-')} · 다음 단계: ③ 심층 분석에서 사다리 확인")
        if not b_b.empty:
            with st.expander(f"🟡 B급 조건부 ({len(b_b)}개) — 빠진 조건이 채워지면 A급", expanded=a_b.empty):
                st.dataframe(pd.DataFrame({"종목": b_b["종목"] + " (" + b_b["티커"] + ")", "섹터": b_b["섹터"], "결론": b_b["결론"],
                                           "단계": b_b["단계"], "빠진 조건": b_b["빠진조건"],
                                           "손절선까지": b_b["손절선까지"].map(_fmt_pct)}), hide_index=True, width="stretch")
        if not c_b.empty:
            st.caption(f"⏳ C급 {len(c_b)}개: " + ", ".join(f"{a} ({m})" for a, m in zip(c_b["종목"], c_b["빠진조건"])) + " — 구조만 맞고 조건이 부족해 매수하지 않습니다.")

        # ---------- ① 섹터 자금 흐름 순위 ----------
        st.subheader("① 섹터 자금 흐름 순위 (돈이 몰리는 순)")
        if ov.empty:
            st.warning("판정된 종목이 없습니다.")
        else:
            show = pd.DataFrame({
                "순위": ov["흐름순위"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{int(v)}위"),
                "시장": ov["시장"], "섹터": ov["섹터"],
                "흐름 점수": ov["흐름점수"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{v:.0f}"),
                "흐름 국면": ov["흐름국면"].fillna("-"),
                "3개월(중앙값)": ov["평균 3개월"].map(_fmt_pct), "1개월(중앙값)": ov["평균 1개월"].map(_fmt_pct),
                "거래대금 증가": ov["거래대금 증가"].map(_fmt_pct),
                "CMF": ov["CMF"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{v:+.2f}"),
                "200일선 위": ov["200일선 위"], "주봉 상승·전환": ov["주봉 상승"],
                "후보": ov["후보"], "🟢매수": ov["🟢매수"], "종목수": ov["종목수"],
            })
            st.dataframe(show, hide_index=True, width="stretch")
            st.caption(f"흐름 점수 = 스캔한 섹터들 사이의 백분위 순위 가중 평균 (3개월 수익률 {FLOW_W['r3']:.0%} · 1개월 {FLOW_W['r1']:.0%} · "
                       f"거래대금 증가 {FLOW_W['surge']:.0%} · CMF {FLOW_W['cmf']:.0%}, 섹터 안 종목들의 중앙값). "
                       "🔥 주도 = 길게도 짧게도 강함 · 🌗 쉬어가는 중 = 강했는데 최근 눌림(가장 노릴 만한 곳) · 🌱 새로 유입 · 🧊 소외. "
                       "지수·레버리지·배당채권 ETF 묶음은 업종이 아니라 순위에서 뺐습니다. 국가·자산까지 포함한 큰 흐름은 🌊 자금 흐름 탭에서 보세요.")

        # ---------- ② 매집 유효 후보 ----------
        st.subheader("② 무릎 매수 후보")
        f1, f3 = st.columns([3, 1])
        with f1:
            stages = st.multiselect("단계 (위에서부터 우선순위)", CANDIDATE_STAGES, default=CANDIDATE_STAGES)
        with f3:
            st.write("")
            no_lev = st.checkbox("레버리지 ETF 제외", value=True)
        cand = res[res["단계"].isin(stages or [])].copy()
        if no_lev:
            cand = cand[cand["섹터"] != "ETF·레버리지(3x)"]
        # 정렬: 단계 우선순위 → 섹터 자금 흐름 순위 → 여력/위험(손익비) → 거래대금 (검증되지 않은 매집 점수는 정렬에 쓰지 않음)
        fmap = {} if ov.empty else {(m_, s_): (r_, q_, sc_) for m_, s_, r_, q_, sc_ in
                                    zip(ov["시장"], ov["섹터"], ov["흐름순위"], ov["흐름국면"], ov["흐름점수"])}
        n_sec = max([v[0] for v in fmap.values() if v[0] is not None and np.isfinite(v[0])] or [1])
        cand["_frank"] = [fmap.get((m_, s_), (None,))[0] for m_, s_ in zip(cand["시장"], cand["섹터"])]
        cand["_frank"] = pd.to_numeric(cand["_frank"], errors="coerce").fillna(n_sec + 1)
        cand["_rr"] = pd.to_numeric(cand["여력위험비"], errors="coerce").fillna(-1)
        cand["_tv"] = pd.to_numeric(cand["거래대금"], errors="coerce").fillna(0)
        cand["_g"] = cand["등급"].map({"A": 0, "B": 1, "C": 3}).fillna(2)
        cand = cand.sort_values(["_g", "_ord", "_frank", "_rr", "_tv"], ascending=[True, True, True, False, False])
        flow_txt = lambda m_, s_: (lambda v: "-" if v is None or v[0] is None or not np.isfinite(v[0]) else f"{int(v[0])}위 {v[1]}")(fmap.get((m_, s_)))

        # ---------- 🏆 추천: 돈이 몰리는 섹터 안의 무릎 매수 후보 ----------
        top_cut = max(3, int(np.ceil(n_sec / 3)))
        rec = cand[(cand["_frank"] <= top_cut) & (~cand["결론"].astype(str).str.startswith("🔴"))].head(10)
        st.markdown(f"##### 🏆 추천 (자금 흐름 상위 {top_cut}개 섹터 안의 후보)")
        if rec.empty:
            st.info("흐름 상위 섹터에서 아직 무릎 매수 후보가 없습니다. 강한 섹터는 대개 이미 올라 있어서, 눌림이 올 때까지 기다리는 게 맞습니다.")
        else:
            for i, (_, r_) in enumerate(rec.iterrows(), 1):
                st.markdown(f"{i}. **{r_['종목']}** ({r_['티커']}) · {r_['섹터']} — 섹터 흐름 {flow_txt(r_['시장'], r_['섹터'])} · "
                            f"{r_['결론']} · {r_['단계']} · 주봉 {r_.get('주봉', '-')} · 레인지 위치 "
                            + ("-" if r_.get("레인지위치") is None or not np.isfinite(r_["레인지위치"]) else f"{r_['레인지위치'] * 100:.0f}%")
                            + f" · 손절선까지 {_fmt_pct(r_['손절선까지'])}")
            st.caption("순서: 단계(🟢 매수 실행 > 대기 > 관찰) → 섹터 흐름 순위 → 여력/위험. 같은 섹터에서 여러 개면 하나만 고르세요. "
                       "주봉이 🔴 하락이면 사다리 리스크가 절반으로 줄어듭니다.")
        if cand.empty:
            st.info("조건에 맞는 후보가 없습니다. 하락장에서는 후보가 없는 게 정상일 수 있습니다 — 억지로 찾지 마세요.")
        else:
            view = pd.DataFrame({
                "등급": cand["등급"].fillna("-"), "결론": cand["결론"],
                "실전": ["✓" if (trade_scope(t_, s_)[0] and "신규 상장" not in str(b_)) else "참고"
                       for t_, s_, b_ in zip(cand["티커"], cand["섹터"], cand.get("비고", pd.Series("", index=cand.index)))], "단계": cand["단계"],
                "종목": cand["종목"] + " (" + cand["티커"] + ")", "섹터": cand["섹터"],
                "실적": cand["실적"].fillna("") if "실적" in cand.columns else "", "빠진 조건": cand["빠진조건"].fillna(""),
                "섹터 흐름": [flow_txt(m_, s_) for m_, s_ in zip(cand["시장"], cand["섹터"])],
                "주봉 추세": cand["주봉"].fillna("-"),
                "3박자(이탈·수축·HL)": cand["진바닥3박자"],
                "현재가": [_fmt_px(v, m) for v, m in zip(cand["현재가"], cand["시장"])],
                "다음 매수가까지": [("지금" if "(지금)" in str(nx) else "돌파 완료" if (b_ and (v is None or not np.isfinite(v))) else _fmt_pct(v))
                                for b_, v, nx in zip(cand["돌파완료"].fillna(False), cand["트리거까지"], cand["다음차수"])],
                "다음 차수": cand["다음차수"].fillna("-"),
                "손절선까지": cand["손절선까지"].map(_fmt_pct),
                "레인지 위치": cand["레인지위치"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{v * 100:.0f}%"),
                "주봉 수요 구간": cand["수요구간"].fillna("-"),
                "보조필터": cand["보조필터"].fillna(0).astype(int).astype(str) + "/7",
                "여력/위험(배)": cand["여력위험비"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{v:.1f}"),
                "200일선": cand["이백일선"], "거래대금(20일)": [_fmt_tv(v, m) for v, m in zip(cand["거래대금"], cand["시장"])],
                "1개월": cand["수익률1M"].map(_fmt_pct),
                "국면(참고)": cand["국면"] + " " + cand["국면점수"].fillna(0).astype(int).astype(str) + "점",
            })
            st.dataframe(view, hide_index=True, width="stretch")
            st.caption("· 손절선 = ICT 사다리의 공통 무효화 손절 (스윕 저점 − 0.25 ATR, 스윕 전이면 예상값) · "
                       "여력/위험 = (목표 − 현재가) ÷ (현재가 − 손절선), 목표는 돌파 전이면 돌파선(IBSL), 돌파 후면 다음 매물대 저항 · "
                       "레인지 위치 = 최근 52주 범위에서의 위치 (50% 아래가 할인 구간) · 주봉 추세 🔴 하락(주봉 CHoCH 전)이면 리스크 절반")
            st.caption("· 🟢는 ICT 사다리 단계(1차 스윕 후 회복 · 2차 CHoCH · 3차 리테스트)에서만 나옵니다. 상세 판단은 ③ 심층 분석(1일)에서 확인하세요.")
            dup = cand["섹터"].value_counts()
            dup = dup[dup >= 2]
            if len(dup):
                st.warning("같은 섹터에서 후보가 여러 개입니다: " + ", ".join(f"{s} {n}개" for s, n in dup.items())
                           + " — 같은 섹터는 사실상 같은 베팅이니 하나만 고르세요.")
            if (cand["섹터"] == "ETF·레버리지(3x)").any():
                st.warning("레버리지 ETF는 횡보장에서 가치가 깎이고(변동성 손실) 하루 만에 크게 움직입니다. 단기·소액으로만 다루세요.")

        with st.expander("📋 전체 결과 (모든 단계) · CSV 저장", expanded=False):
            allv = res.sort_values(["_ord", "시장", "섹터"]).drop(columns=[c for c in ("_ord", "_rr", "_tv", "_frank", "_g", "_chk", "_kind", "_tranche", "_earn") if c in res.columns])
            st.dataframe(allv, hide_index=True, width="stretch")
            st.download_button("⬇️ 오늘 스캔 결과 CSV로 저장 (나중에 성과 확인용)",
                               allv.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"screen_{st.session_state.get('scan_time', '')[:10]}.csv", mime="text/csv")

        # ---------- ③ 심층 분석 ----------
        st.subheader("③ 심층 분석")
        pool = cand if not cand.empty else res[res["단계"] != "⚠️ 데이터 오류"]
        if st.checkbox("후보가 아닌 종목도 목록에 보기", value=cand.empty):
            pool = res[res["단계"] != "⚠️ 데이터 오류"].sort_values(["_ord", "시장", "섹터"])
        if pool.empty:
            st.info("분석할 종목이 없습니다.")
        else:
            opts = list(zip(pool["시장"], pool["티커"], pool["종목"], pool["단계"], pool["결론"].fillna("-")))
            pick = st.selectbox("종목 선택", opts, format_func=lambda o: f"{o[4]} · {o[3]} · {o[2]} ({o[1]}) · {o[0]}")
            p_mk, p_tk, p_nm = pick[0], pick[1], pick[2]
            st.markdown(f"#### {p_nm} ({p_tk})")
            c1, c2 = st.columns([1.3, 2])
            with c2:
                selected_tf = st.radio("프레임 선택", TF_OPTIONS, index=3, horizontal=True, key="scr_tf")
                show_hist = st.checkbox("과거 국면 표시 (검증용)", key="scr_hist")
            if p_mk == "🪙 코인":
                df, source, err = load_crypto(p_tk, selected_tf)
                if df.empty:
                    st.error(f"데이터 로드 실패 → {err}")
                else:
                    htf_df = load_htf_safe(lambda tf: load_crypto(p_tk, tf), UPPER_TF.get(selected_tf))
                    render_dashboard_safe(df, c1, c2, show_hist, rate_text=KRW_RATE, rate_chart=1.0,
                                          captions=(f"데이터 소스: {source} · 환율: {KRW_SRC}",), tf_label=selected_tf,
                                          htf=htf_df, qty_dec=CRYPTO_QTY_DEC,
                                          premium=upbit_premium(p_tk) if selected_tf == "1일" else None, long_mode=True)
            else:
                df, err = load_yf_cached(p_tk, selected_tf)
                if df.empty:
                    st.error(f"데이터 로드 실패 → {err}")
                else:
                    rate = 1.0 if p_mk == "🇰🇷 국내 (KOSPI)" else KRW_RATE
                    caps = () if rate == 1.0 else (f"환율 적용: 1 USD = {KRW_RATE:,.0f} KRW ({KRW_SRC})",)
                    htf_df = load_htf_safe(lambda tf: load_yf_cached(p_tk, tf), UPPER_TF.get(selected_tf))
                    render_dashboard_safe(df, c1, c2, show_hist, rate_text=rate, rate_chart=rate, captions=caps,
                                          tf_label=selected_tf, htf=htf_df, qty_dec=(0 if rate == 1.0 else US_QTY_DEC))

# ==========================================
# 0. 🔰 쉬운 보기 (초보자용: 신호등 하나 + 숫자 세 개 + 다음에 볼 가격)
# ==========================================
elif market_choice == "🟢 오늘의 매수":
    try:
        render_today()
    except Exception as e:
        st.error(f"오늘의 매수 목록을 만들지 못했어요 ({type(e).__name__}: {e}). 텔레그램 알림과 🔍 종목 상세로 확인하세요.")
    try:
        render_today_bottom()
    except Exception as e:
        st.caption(f"후보 종목 바닥 흔적을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "🔰 쉬운 보기 (Beginner)":
    _title("🔍 종목 상세")
    st.caption("**지금 사도 되는지, 얼마에, 몇 주**를 쉬운 말로 보여 드려요. 아래 '전문가 근거'에서 ICT 분석을 볼 수 있어요.")
    ev = None

    e1, e2 = st.columns([1, 2])
    with e1:
        e_mk = st.radio("시장", list(SCREEN_UNIVERSE.keys()), horizontal=True, key="easy_mk")
    with e2:
        e_opts = [f"{n} ({t})" for items in full_universe(e_mk).values() for t, n in items] + ["직접 입력"]
        if st.session_state.get("easy_pick") not in e_opts:          # 시장을 바꾸면 그 시장의 첫 종목으로
            st.session_state["easy_pick"] = e_opts[0]
        e_pick = st.selectbox("종목", e_opts, key="easy_pick")
    e_tk = (st.text_input("티커 입력 (예: 005930.KS, AAPL, BTC/USDT)", value="", key="easy_tk") or "").strip().upper() \
        if e_pick == "직접 입력" else e_pick.rsplit("(", 1)[-1].rstrip(")")
    e_name = e_pick.rsplit(" (", 1)[0] if e_pick != "직접 입력" else e_tk
    e_goal = st.radio("투자 목적", ["단기 (몇 주~몇 달 · 손절 있음)", "장기 적립 (몇 년 · 손절 없음)"], horizontal=True, key="easy_goal",
                      index=1 if e_mk == "🪙 코인" else 0)
    e_long = e_goal.startswith("장기")
    e_coin, e_kr = e_mk == "🪙 코인", e_mk == "🇰🇷 국내 (KOSPI)"
    e_rate = 1.0 if e_kr else KRW_RATE
    e_qdec = CRYPTO_QTY_DEC if e_coin else (0 if e_kr else US_QTY_DEC)

    if not e_tk:
        st.info("종목을 고르거나 티커를 입력하세요.")
    else:
        if e_coin:
            e_df, _src, e_err = load_crypto(e_tk, "1일")
        else:
            e_df, e_err = load_yf_cached(e_tk, "1일")
        if e_df is None or e_df.empty:
            st.error(f"가격을 불러오지 못했어요 → {e_err}")
        else:
            try:
                ev = easy_view(e_df, e_rate, e_qdec, EQUITY, ticker=e_tk)
            except Exception as e:
                ev = None
                st.error(f"분석하지 못했어요 ({type(e).__name__}). 판단이 안 될 때는 사지 않는 게 원칙이에요.")
            if ev:
                render_easy(ev, e_name, e_rate, e_qdec, e_long, premium=upbit_premium(e_tk) if e_coin else None)

    # ---------- 매수 계획 표 · 전문가 근거 ----------
    if e_tk and ev:
        if not e_long:
            try:
                render_ladder(ev['v'], ev['lad'], ev['curr'], e_rate, e_qdec, EQUITY)
            except Exception:
                pass
        try:
            render_tech_summary(ev['df'], kr=e_kr, key="easy_tech")
        except Exception as e:
            st.caption(f"기술적 지표 요약을 만들지 못했어요 ({type(e).__name__}).")
        with st.expander("🧭 전문가 근거 (주봉 수요 구간 · 일봉 스윕/CHoCH · 보조 필터)"):
            try:
                render_ict_box(ev['ict'], ev['info'], e_rate)
            except Exception as e:
                st.caption(f"표시하지 못했어요 ({type(e).__name__}).")
            st.caption("차트·국면 엔진 등 전체 전문가 화면은 사이드바 '📚 참고 시장'에서 볼 수 있어요.")

# ==========================================
# 6-0. 🌊 글로벌 자금 흐름 (어디로 돈이 몰리는가 → 그 안에서 싸게 살 곳)
# ==========================================
elif market_choice == "🧭 시장 국면 (참고)":
    try:
        render_regime()
    except Exception as e:
        st.error(f"시장 국면 화면을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "🌱 장기 투자 (위성)":
    try:
        render_longterm()
    except Exception as e:
        st.error(f"장기 투자 화면을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "🏠 홈":
    try:
        render_home()
    except Exception as e:
        st.error(f"홈 화면을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "💵 금리 국면":
    try:
        render_rate()
    except Exception as e:
        st.error(f"금리 국면 화면을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "🧺 금리별 유리한 자산":
    try:
        render_rate_assets()
    except Exception as e:
        st.error(f"금리별 자산 화면을 만들지 못했어요 ({type(e).__name__}: {e}).")

elif market_choice == "🌊 자금 흐름 (Money Flow)":
    st.title("🌊 글로벌 자금 흐름")
    st.caption("업종 · 테마 · 국가 · 자산 ETF를 같은 달러 기준으로 비교해 큰돈이 어디로 움직이는지 봅니다. "
               "흐름이 강한 곳을 고른 뒤, 그 안에서 **눌림(할인 구간 · 수요 구간)** 에 온 종목을 스크리너와 종목 화면에서 찾습니다.")
    try:
        with st.spinner("ETF 데이터를 불러오는 중... (1시간 저장)"):
            frows = scan_flow()
        ft = flow_table(frows)
    except Exception as e:
        frows, ft = [], pd.DataFrame()
        st.error(f"자금 흐름 데이터를 불러오지 못했습니다 ({type(e).__name__}). 잠시 뒤 다시 시도하세요.")
    if ft is None or ft.empty:
        st.info("표시할 데이터가 없습니다.")
    else:
        miss = [r["티커"] for r in frows if r.get("오류")]
        bench = ft[ft["티커"] == FLOW_BENCH]
        lead = ft[ft["흐름국면"] == FLOW_QUAD["주도"]]
        k1, k2, k3, k4 = st.columns(4)
        top = ft.iloc[0]
        k1.metric("가장 강한 흐름", f"{top['이름']} ({top['티커']})", f"점수 {top['흐름점수']:.0f}", delta_color="off")
        k2.metric("🔥 주도 그룹 수", f"{len(lead)}개 / {len(ft)}개")
        if not bench.empty:
            k3.metric("기준: S&P500 3개월", _fmt_pct(bench.iloc[0]["r3"]), f"1개월 {_fmt_pct(bench.iloc[0]['r1'])}", delta_color="off")
        risk_on = ft[ft["티커"].isin(["SMH", "XLK", "ARKK", "BTC-USD"])]["흐름점수"].mean()
        risk_off = ft[ft["티커"].isin(["TLT", "GLD", "XLU", "XLP", "UUP"])]["흐름점수"].mean()
        if np.isfinite(risk_on) and np.isfinite(risk_off):
            k4.metric("위험 선호 (성장 − 방어)", f"{risk_on - risk_off:+.0f}점",
                      "성장·위험자산 쪽으로 쏠림" if risk_on > risk_off + 10 else "방어자산 쪽으로 쏠림" if risk_off > risk_on + 10 else "뚜렷한 쏠림 없음",
                      delta_color="off")

        # ---------- ① 흐름 순위 ----------
        st.subheader("① 자금 흐름 순위")
        grp_pick = st.radio("보기", ["전체"] + list(FLOW_UNIVERSE.keys()), horizontal=True, key="flow_grp")
        fv = ft if grp_pick == "전체" else ft[ft["그룹"] == grp_pick]
        try:
            topn = fv.head(15).iloc[::-1]
            fig = go.Figure(data=[go.Bar(x=topn["흐름점수"], y=topn["이름"] + " (" + topn["티커"] + ")", orientation="h",
                                         marker_color=["#e53935" if q == FLOW_QUAD["주도"] else "#fb8c00" if q == FLOW_QUAD["약화"]
                                                       else "#43a047" if q == FLOW_QUAD["개선"] else "#90a4ae" for q in topn["흐름국면"]],
                                         text=topn["흐름국면"], textposition="inside")])
            fig.update_layout(height=max(320, 26 * len(topn)), margin=dict(l=10, r=10, t=10, b=10), xaxis_title="흐름 점수 (0~100)",
                              template="plotly_dark", xaxis=dict(range=[0, 100]))
            st.plotly_chart(fig, width="stretch")
        except Exception:
            pass
        tbl = pd.DataFrame({
            "순위": fv["흐름순위"], "그룹": fv["그룹"], "이름": fv["이름"] + " (" + fv["티커"] + ")",
            "흐름 점수": fv["흐름점수"].astype(int), "국면": fv["흐름국면"],
            "1개월": fv["r1"].map(_fmt_pct), "3개월": fv["r3"].map(_fmt_pct), "6개월": fv["r6"].map(_fmt_pct),
            "S&P 대비 3개월": fv["rs3"].map(_fmt_pct), "S&P 대비 1개월": fv["rs1"].map(_fmt_pct),
            "거래대금 증가": fv["surge"].map(_fmt_pct), "CMF(매집 압력)": fv["cmf"].map(lambda v: "-" if v is None or not np.isfinite(v) else f"{v:+.2f}"),
            "50일선 대비": fv["d50"].map(_fmt_pct), "200일선": fv["above200"].map(lambda b: "위" if b is True else "아래" if b is False else "-"),
            "강한 흐름 속 눌림": fv["눌림"].map(lambda b: "🎯" if b else ""),
            "추세(6개월)": fv["spark"],
        })
        try:
            st.dataframe(tbl, hide_index=True, width="stretch",
                         column_config={"추세(6개월)": st.column_config.LineChartColumn("추세(6개월)"),
                                        "흐름 점수": st.column_config.ProgressColumn("흐름 점수", min_value=0, max_value=100, format="%d")})
        except Exception:
            st.dataframe(tbl.drop(columns=["추세(6개월)"]), hide_index=True, width="stretch")
        st.caption(f"흐름 점수 = 이 목록 안에서의 백분위 순위를 가중 평균 (3개월 수익률 {FLOW_W['r3']:.0%} · 1개월 {FLOW_W['r1']:.0%} · "
                   f"거래대금 증가 {FLOW_W['surge']:.0%} · CMF {FLOW_W['cmf']:.0%}). 국면: 🔥 주도 = 3개월·1개월 모두 상위 절반 · "
                   "🌗 쉬어가는 중 = 3개월은 강한데 최근 1개월이 약함(눌림 후보) · 🌱 새로 유입 = 최근 1개월만 강함 · 🧊 소외 = 둘 다 약함. "
                   "거래대금 증가 = 최근 20일 평균 ÷ 그 전 120일 평균 − 1 · CMF = 종가가 하루 범위 위쪽에서 끝난 날의 거래량 비중(+면 매수 우위).")
        if miss:
            st.caption("조회 실패로 빠진 티커: " + ", ".join(miss))

        # ---------- ② 순환 지도 ----------
        st.subheader("② 순환 지도 (3개월 강도 × 최근 1개월 강도)")
        try:
            sc = ft.dropna(subset=["rs3", "rs1"])
            fig2 = go.Figure()
            for q, col in ((FLOW_QUAD["주도"], "#e53935"), (FLOW_QUAD["약화"], "#fb8c00"), (FLOW_QUAD["개선"], "#43a047"), (FLOW_QUAD["침체"], "#90a4ae")):
                g = sc[sc["흐름국면"] == q]
                if not g.empty:
                    fig2.add_trace(go.Scatter(x=g["rs3"] * 100, y=g["rs1"] * 100, mode="markers+text", name=q, text=g["이름"],
                                              textposition="top center", marker=dict(size=11, color=col)))
            fig2.add_hline(y=0, line_dash="dot", line_color="#888")
            fig2.add_vline(x=0, line_dash="dot", line_color="#888")
            fig2.update_layout(height=520, template="plotly_dark", margin=dict(l=10, r=10, t=10, b=10),
                               xaxis_title="S&P500 대비 3개월 (%)", yaxis_title="S&P500 대비 1개월 (%)")
            st.plotly_chart(fig2, width="stretch")
            st.caption("오른쪽 위 = 길게도 짧게도 강한 곳(주도) · 오른쪽 아래 = 강했지만 최근 쉬는 곳(눌림 매수를 노릴 곳) · "
                       "왼쪽 위 = 새로 돈이 들어오기 시작한 곳 · 왼쪽 아래 = 소외. 보통 시계 반대 방향(개선 → 주도 → 약화 → 침체)으로 돕니다.")
        except Exception:
            st.caption("순환 지도를 그리지 못했습니다.")

        # ---------- ③ 흐름 → 싸게 살 곳 ----------
        st.subheader("③ 흐름이 강한 곳에서 싸게 살 곳 찾기")
        pb = ft[ft["눌림"]]
        if pb.empty:
            st.info(f"지금은 '흐름 점수 {FLOW_PULLBACK_MIN}점 이상 · 3개월 강도 상위 · 200일선 위 · 최근 1개월 하락 또는 50일선 ±3% 이내'인 눌림 그룹이 없습니다. "
                    "강한 곳은 이미 많이 올랐거나, 쉬는 곳은 추세가 꺾인 상태입니다 — 추격하지 말고 눌림을 기다리세요.")
        else:
            st.success("🎯 강한 흐름 속 눌림: " + " · ".join(f"**{r['이름']}**({r['티커']}, {r['흐름점수']:.0f}점, 1개월 {_fmt_pct(r['r1'])})"
                                                      for _, r in pb.iterrows()))
        hot = ft[(ft["흐름점수"] >= FLOW_PULLBACK_MIN) & ft["티커"].isin(FLOW_TO_SECTORS.keys())]
        secs = []
        for _, r in hot.iterrows():
            for sname in FLOW_TO_SECTORS[r["티커"]]:
                if sname not in secs:
                    secs.append(sname)
        if secs:
            st.markdown("**흐름이 강한 테마와 연결된 스크리너 섹터**: " + " · ".join(secs))
        rows_sc = st.session_state.get("scan_rows")
        if rows_sc and secs:
            rs_df = pd.DataFrame(rows_sc)
            if "섹터" in rs_df.columns and "단계" in rs_df.columns:
                cc = rs_df[rs_df["섹터"].isin(secs) & rs_df["단계"].isin(CANDIDATE_STAGES)].copy()
                if cc.empty:
                    st.info("마지막 스크리너 결과에서 이 섹터들의 매수 후보는 없습니다. (강한 섹터가 아직 눌리지 않았다는 뜻일 수 있습니다)")
                else:
                    cc["_ord"] = cc["단계"].map({x: i for i, x in enumerate(STAGE_ORDER)}).fillna(99)
                    cc = cc.sort_values("_ord")
                    st.dataframe(pd.DataFrame({"결론": cc["결론"], "단계": cc["단계"], "종목": cc["종목"] + " (" + cc["티커"] + ")",
                                               "섹터": cc["섹터"], "레인지 위치": cc.get("레인지위치", pd.Series(dtype=float)).map(
                                                   lambda v: "-" if v is None or not np.isfinite(v) else f"{v * 100:.0f}%"),
                                               "주봉": cc.get("주봉", "-")}), hide_index=True, width="stretch")
                    st.caption(f"마지막 스크리너 스캔({st.session_state.get('scan_time', '')}) 기준. 상세 판단은 🔎 스크리너 ③ 심층 분석에서 확인하세요.")
        elif secs:
            st.info("🔎 스크리너 탭에서 스캔을 한 번 돌리면, 여기서 이 섹터들의 매수 후보를 바로 보여줍니다.")
        st.caption("※ '저평가'는 재무 지표가 아니라 기술적 위치(눌림 · 할인 구간 · 수요 구간)를 뜻합니다. "
                   "흐름 점수는 과거 수익률 기반이라 방향이 바뀌는 시점은 늦게 잡힙니다 — 순위는 '어디를 볼지'를 정하는 용도로 쓰세요.")

# ==========================================
# 7. 💼 포지션 관리 (손절 · 추가 매수 · 익절 · 매도를 한 화면에서)
# ==========================================
elif market_choice == "💼 포지션 관리 (Position)":
    st.title("💼 포지션 관리")
    st.caption("이미 산 종목 하나를 넣으면 지금 할 일(손절 · 보유 · 전량 매도)과 손절가, 손절 시 손실 금액을 계산합니다. "
               "새로 살 종목·수량은 🟢 오늘의 매수와 🔍 종목 상세에서, 산 뒤의 관리는 이 탭에서 합니다. (일봉 기준, 장 마감 후 확인 권장)")

    s1, s2 = st.columns([1, 2])
    with s1:
        mk = st.selectbox("시장", list(SCREEN_UNIVERSE.keys()), key="pos_mk")
    with s2:
        opts = [f"{t} ({n})" for items in full_universe(mk).values() for t, n in items] + ["직접 입력"]
        pick = st.selectbox("보유 종목", opts, key="pos_pick")
    tk = (st.text_input("티커 직접 입력 (예: 005930.KS, AAPL, BTC/USDT)", value="", key="pos_tk") or "").strip().upper() \
        if pick == "직접 입력" else pick.split(" ")[0]
    is_kr, is_coin = mk == "🇰🇷 국내 (KOSPI)", mk == "🪙 코인"
    unit = "원" if is_kr else ("USDT" if is_coin else "달러")
    qdec = CRYPTO_QTY_DEC if is_coin else (US_QTY_DEC if mk == "🇺🇸 미국" else 0)
    fx = 1.0 if is_kr else KRW_RATE

    a1, a2 = st.columns(2)
    with a1:
        avg_px = st.number_input(f"평단가 ({unit})", min_value=0.0, value=0.0, step=1.0 if is_kr else 0.01,
                                 format="%.0f" if is_kr else "%.4f", key="sell_avg")
    with a2:
        qty = st.number_input("보유 수량", min_value=0.0, value=0.0, step=1.0 if qdec == 0 else 0.0001,
                              format="%.0f" if qdec == 0 else "%.4f", key="sell_qty")
    mode = POS_MODES[0]                             # v1.1~: 1차에 한 번에 산 것으로 봄 (추가 매수 없음)
    exit_mode = "valid"                             # v1.2: 청산은 A 하나 (본전 후 22일 최고가 − 3 ATR, 백테스트와 같은 계산)
    tp1_done = False
    b1, b2 = st.columns([1, 2])
    entry_date = None
    with b1:
        try:
            entry_date = st.date_input("첫 매수일 (체결일)", value=None, key="pos_entry_date",
                                       help="넣으면 매수 후 지나온 봉을 모두 따라가 백테스트와 똑같은 손절선을 계산합니다. 꼭 넣으세요.")
        except Exception:
            entry_date = None
    with b2:
        st.caption("매도 방식: **추세 추종 (A)** — 종가가 손익분기선 위로 마감하면 손절을 평단으로, 그 뒤 '최근 22봉 최고가 − 3 ATR'을 "
                   "종가로 깨면 다음 날 시가 전량. 부분 익절·추가 매수는 하지 않아요 (v1.2 검증 결과). 주 1회 + 크게 빠진 날 저녁에 확인하세요.")
    bought = 0 if mode == POS_MODES[3] else POS_MODES.index(mode) + 1
    avg_px = avg_px if isinstance(avg_px, (int, float)) else 0.0
    qty = qty if isinstance(qty, (int, float)) else 0.0
    tp1_done = bool(tp1_done)

    if not tk:
        st.info("티커를 입력하세요.")
    else:
        if is_coin:
            df, _src, err = load_crypto(tk, "1일")
        else:
            df, err = load_yf_cached(tk, "1일")
        if df is None or df.empty:
            st.error(f"⛔ 데이터 로드 실패 → {err}")
        elif avg_px <= 0 or qty <= 0:
            st.info(f"현재가 {_fmt_price(float(df['close'].iloc[-1]))} {unit} · 평단가와 보유 수량을 입력하면 관리 계획을 계산합니다.")
        else:
            try:
                sug, sug_src = position_suggest_stop(df, avg_px, qty, bought, qdec, EQUITY, fx)
                my_stop = st.number_input(f"🛑 내 손절가 ({unit}) — 매수할 때 정한 값이 있으면 그 값을 넣으세요", min_value=0.0,
                                          value=float(round(sug, 4 if not is_kr else 0)), format="%.0f" if is_kr else "%.4f",
                                          key=f"pos_stop_{tk}_{bought}", help=f"기본값: {sug_src}. 손절가는 올리기만 하고 내리지 않습니다.")
                my_stop = my_stop if isinstance(my_stop, (int, float)) and my_stop > 0 else sug
                pp = position_plan(df, avg_px, qty, bought, tp1_done, my_stop, qdec, EQUITY, fx, exit_mode=exit_mode,
                                   entry_date=entry_date)
            except Exception as e:
                pp = None
                st.error(f"분석 실패 ({type(e).__name__}: {e}) — 판단이 안 될 때는 매수할 때 정한 손절가를 지키세요.")
            if pp:
                def money(v):
                    if v is None:
                        return "-"
                    return f"₩{v:,.0f}" if is_kr else f"${v:,.2f} (≈₩{v * fx:,.0f})"
                def pxs(v):
                    return "-" if v is None else (f"₩{v:,.0f}" if is_kr else f"${v:,.4g}" if v < 1 else f"${v:,.2f}")
                def pxm(v):                       # 마크다운용: $가 수식 기호로 읽히지 않게
                    return pxs(v).replace("$", "\\$")
                def qtxt(q):
                    return _qty_txt(q, qdec)
                sty = POS_STYLE[pp['action']]
                title = sty['title'] + (f" — {pp['add_row']['n']}차" if pp['action'] == "ADD" and pp['add_row'] else "")
                st.markdown(
                    f"""<div style="background:{sty['bg']};color:#fff;padding:16px 20px;border-radius:12px;margin:6px 0 10px 0">
<div style="font-size:28px;font-weight:800;line-height:1.25">{title}</div>
<div style="font-size:15px;opacity:.95;margin-top:6px">{'<br>'.join(pp['reasons'])}</div></div>""", unsafe_allow_html=True)

                m1, m2, m3, m4 = st.columns(4)
                m1.metric("현재가", pxs(pp['px']), f"평단 대비 {pp['pnl_pct']:+.1f}%")
                m2.metric("🛑 손절가", pxs(pp['stop']), f"현재가 대비 {pp['dist'] * 100:+.1f}%", delta_color="off")
                m3.metric("손절 시 손익", f"₩{pp['loss_krw']:,.0f}", f"총자산의 {pp['loss_pct']:+.2f}%", delta_color="off")
                m4.metric("평가손익", money(pp['pnl']))
                st.caption(f"손절가 기준: {pp['stop_kind']} · 총자산은 사이드바 값(₩{EQUITY:,.0f}) 기준")
                if pp['loss_pct'] < -RISK_PER_TRADE * 1.5:
                    st.warning(f"손절 시 손실이 총자산의 {abs(pp['loss_pct']):.1f}%로, 1회 허용 손실({RISK_PER_TRADE:g}%)보다 큽니다. "
                               "다음부터는 수량을 줄이거나, 지금 일부를 줄여 손실 한도를 맞추는 것을 검토하세요.")

                st.markdown("##### 📋 지금 걸어 둘 주문")
                rows = [{"주문": "🛑 손절 (스탑 감시 주문)", "가격": pxs(pp['stop']), "수량": qtxt(qty), "체결 시 손익": money(pp['loss'])}]
                if pp.get('valid'):
                    if pp['action'] in ("STOP", "EXIT"):
                        rows = [{"주문": "🔴 전량 매도 (다음 장 시가)", "가격": pxs(pp['px']), "수량": qtxt(qty), "체결 시 손익": money(pp['pnl'])}]
                    elif pp.get('intraday'):
                        rows = [{"주문": "🛑 손절 스탑 주문 (장중 · 이 가격에 닿으면 체결)", "가격": pxs(pp['stop']), "수량": qtxt(qty),
                                 "체결 시 손익": money(pp['loss'])}]
                    else:
                        rows = [{"주문": "📉 종가 감시 (스탑 주문 아님): 종가가 이 아래로 마감하면 다음 날 시가 전량 매도", "가격": pxs(pp['stop']),
                                 "수량": qtxt(qty), "체결 시 손익": f"약 {money(pp['loss'])}"}]
                    if pp.get('be_line') and not pp.get('be_hit') and pp['action'] not in ("STOP", "EXIT"):
                        rows.append({"주문": f"⬆️ 본절 이동 기준 ({pp.get('be_src', '')} · 종가가 이 위로 마감하면 손절가 → 평단가)",
                                     "가격": pxs(pp['be_line']), "수량": "-", "체결 시 손익": "-"})
                    ln = (pp.get('vx') or {}).get('line')
                    if ln and pp['action'] not in ("STOP", "EXIT") and (not pp.get('be_hit') or pp.get('intraday')):
                        rows.append({"주문": f"📏 지금의 추세선 (참고 · 최근 {EXIT_TRAIL_N}봉 최고가 − {EXIT_TRAIL_ATR:g} ATR · 평단을 넘으면 이 선이 손절선이 됨)",
                                     "가격": pxs(ln), "수량": "-", "체결 시 손익": "-"})
                    st.dataframe(pd.DataFrame(rows), hide_index=True)
                    if pp.get('risk'):
                        st.caption(f"1R(평단 − 매수 때 손절가) = {pxm(pp['risk'])} ({pp['risk'] / avg_px * 100:.1f}%) · 지금 {pp['pnl_pct']:+.1f}% "
                                   f"= {(pp['px'] - avg_px) / pp['risk']:+.2f}R")
                    a_ = pp['r'].get('atr')
                    if a_:
                        st.caption(f"ATR(14일) = {pxm(a_)} · 3 ATR = {pxm(3 * a_)} ({3 * a_ / avg_px * 100:.1f}%) · "
                                   f"트레일링이 평단을 넘으려면 최근 {EXIT_TRAIL_N}봉 최고가가 {pxm(avg_px + EXIT_TRAIL_ATR * a_)} (평단 + {EXIT_TRAIL_ATR:g} ATR) 이상이어야 함")
                    st.markdown("##### 🧭 손절선이 바뀌는 순서 (백테스트와 같은 규칙)")
                    st.markdown(f"1. **처음**: 매수 때 정한 손절가({pxm(my_stop)})에 **장중 스탑 주문**. 내리지 않고, 그 아래에서 추가 매수하지 않습니다.")
                    st.markdown(f"2. **종가가 {pxm(pp['be_line']) if pp.get('be_line') else '돌파선'} 위로 마감**하면: 손절가를 **평단가({pxm(avg_px)})**로 올립니다 (장중 스탑 유지)."
                                + (f" ✅ {_tdate(pp['vx']['be_time'])} 완료" if pp.get('be_hit') and pp['vx'].get('be_time') is not None else (" ✅ 완료" if pp.get('be_hit') else "")))
                    st.markdown(f"3. **그 뒤 매일**: 손절선 = max(지금 손절선, 최근 {EXIT_TRAIL_N}봉 최고가 − {EXIT_TRAIL_ATR:g} ATR) — 올리기만 합니다. "
                                "손절선이 평단보다 높아지면 장중 스탑 대신 **종가가 손절선 아래로 마감한 날 → 다음 날 시가 전량 매도**.")
                    st.markdown("4. **부분 익절·목표가 익절·추가 매수는 하지 않습니다** (v1.2 검증: 일찍 팔면 큰 추세를 놓쳐 신호당 −0.06~−0.35R, "
                                "눌림 추매는 효과가 2025년 한 해에 몰려 보류). 꺾임 경고는 참고만 합니다.")
                    st.markdown("5. **관리 주기**: 주 1회 이 화면에서 손절선을 확인해 조건주문을 올리고, 크게 빠진 날은 장 마감 후 한 번 더 확인합니다. "
                                "텔레그램 알림에 보유 종목(holdings.txt)을 적어 두면 매도·본전 이동을 알려 줍니다.")
                if not pp.get('valid'):
                    if pp['action'] in ("STOP", "EXIT"):
                        rows = [{"주문": "🔴 다음 봉 시가에 전량 매도", "가격": pxs(pp['px']), "수량": qtxt(qty), "체결 시 손익": money(pp['pnl'])}]
                    elif pp['action'] == "HALF":
                        q1 = _qty_floor(qty * 0.5, qdec)
                        rows.insert(0, {"주문": "🟠 지금 절반 매도", "가격": pxs(pp['px']), "수량": qtxt(q1), "체결 시 손익": money((pp['px'] - avg_px) * q1)})
                    elif pp['action'] == "TP1":
                        q1 = _qty_floor(qty * 0.5, qdec)
                        rows.insert(0, {"주문": f"🟠 지금 절반 매도 (1차 익절 · {pp['tp_label']} 도달)", "가격": pxs(pp['px']), "수량": qtxt(q1),
                                        "체결 시 손익": money((pp['px'] - avg_px) * q1)})
                        rows.append({"주문": "⬆️ 매도 후 남은 물량 손절가", "가격": pxs(max(avg_px, pp['stop'])), "수량": qtxt(qty - q1), "체결 시 손익": "본절 이상"})
                    elif not tp1_done and pp['tp']:
                        q1 = _qty_floor(qty * 0.5, qdec)
                        rows.append({"주문": f"🎯 1차 익절 지정가 ({pp['tp_label']})", "가격": pxs(pp['tp']), "수량": qtxt(q1),
                                     "체결 시 손익": money((pp['tp'] - avg_px) * q1)})
                    if pp.get('be_line') and not pp.get('be_hit') and pp['action'] not in ("STOP", "EXIT"):
                        rows.append({"주문": "⬆️ 본절 이동 기준 (종가 돌파 시 손절가 → 평단가)", "가격": pxs(pp['be_line']), "수량": "-", "체결 시 손익": "-"})
                    if pp['action'] == "ADD" and pp['add_row']:
                        ar = pp['add_row']
                        rows.append({"주문": f"🔵 {ar['n']}차 추가 매수", "가격": pxs(ar['price'] / fx),
                                     "수량": qtxt(ar['qty']), "체결 시 손익": "-"})
                    if (tp1_done or bought == 0 or pp.get('be_hit')) and pp['trail']:
                        rows.append({"주문": "📈 트레일링 (매일 올리기만)", "가격": pxs(pp['trail']), "수량": "남은 물량 전부", "체결 시 손익": money((pp['trail'] - avg_px) * qty)})
                    st.dataframe(pd.DataFrame(rows), hide_index=True)

                    st.markdown("##### 🧭 손절가가 바뀌는 순서")
                    if bought == 0:
                        st.markdown(f"- 사다리와 무관하게 산 종목은 **내 손절가와 트레일링({pxm(pp['trail'])}) 중 높은 값**을 손절가로 씁니다. "
                                    "트레일링은 매일 올리기만 하고, 구조 붕괴 신호가 나오면 전량, 고점 징후가 2개 이상이면 절반을 정리합니다.")
                    if bought and pp.get('trend'):
                        st.markdown(f"1. **추세 확인 전**: 매수 때 정한 손절가({pxm(my_stop)})를 그대로 둡니다. 내리지 않고, 그 아래에서 추가 매수하지 않습니다.")
                        st.markdown(f"2. **종가가 {pxm(pp['be_line']) if pp.get('be_line') else '돌파선'} 위로 올라서면**: 손절가를 **평단가({pxm(avg_px)}) 이상**으로 올립니다." + (" ✅ 완료" if pp.get('be_hit') else ""))
                        st.markdown(f"3. **상승 추세 동안**: 트레일링({pxm(pp['trail'])} · 최근 {SELL_TRAIL_N}봉 고점 − {TP3_TRAIL_ATR:g} ATR)을 따라 손절가를 올리며 보유합니다.")
                        st.markdown("4. **꺾임 경고 2개 이상**(20일선 이탈·약세 다이버전스·고점 윗꼬리·거래량 동반 음봉 등) → **절반 매도** · "
                                    "**구조 붕괴**(직전 저점 종가 이탈) 또는 **트레일링 이탈** → **나머지 매도**")
                    elif bought:
                        st.markdown(f"1. **1차 익절 전**: 매수 때 정한 손절가({pxm(my_stop)})를 그대로 둡니다. 가격이 빠져도 **내리지 않고, 그 아래에서 추가 매수하지 않습니다.**")
                        st.markdown(f"2. **1차 익절({pxm(pp['tp']) if pp['tp'] else '-'} · 평단 + 손절폭의 {POS_TP1_R:g}배 이상 첫 저항) 후**: 손절가를 **평단가({pxm(avg_px)}) 이상**으로 올려 남은 물량을 무위험으로 만듭니다.")
                        st.markdown(f"3. **그 뒤**: 트레일링({pxm(pp['trail'])} · 최근 {SELL_TRAIL_N}봉 고점 − {TP3_TRAIL_ATR:g} ATR)이 더 높아지면 그 값으로 계속 올립니다.")

                ict = pp['ict']
                wi = (ict or {}).get('wict') or {}
                wm = W_STATE_META.get(wi.get('state', "W_NA"))
                with st.expander("🔍 판단 근거 (주봉 추세 · ICT 단계 · 매도 신호)", expanded=pp['action'] not in ("HOLD",)):
                    st.markdown(f"- 주봉 추세: {wm['icon']} {wm['label']}" + (f" · 전환 기준선 {pxm(wi['level'])} ({wi['dist'] * 100:+.1f}%)" if wi.get('level') else ""))
                    st.markdown(f"- 일봉 ICT 단계: {ICT_STAGE_LABEL.get(ict.get('stage'), ict.get('stage'))}")
                    st.markdown(f"- 구조 붕괴 신호: " + (" · ".join(pp['r']['hard']) if pp['r']['hard'] else "없음"))
                    st.markdown(f"- 꺾임 경고·고점 징후 ({len(pp['r']['soft'])}개, 참고용 · 매도 판단에 쓰지 않음): " + (" · ".join(pp['r']['soft']) if pp['r']['soft'] else "없음"))

                fibs = calculate_fibonacci_levels(df)
                lines = [(avg_px, "평단가", "#7e57c2"), (pp['stop'], "손절가", "#ef5350")]
                if pp['tp'] and not tp1_done:
                    lines.append((pp['tp'], "1차 익절(50%)", "#26a69a"))
                if pp['trail'] and not pp.get('valid') and (tp1_done or bought == 0 or pp.get('be_hit')):
                    lines.append((pp['trail'], "트레일링", "#ffa726"))
                if pp.get('be_line') and not pp.get('be_hit'):
                    lines.append((pp['be_line'], "본절 이동 기준", "#26a69a"))
                st.plotly_chart(build_chart(df, fibs, 1.0, None, pp['r']['info'], None, extra_lines=lines,
                                            zones=(ict or {}).get('zones')), width="stretch")
                st.caption("※ 규칙 기반 참고 도구이며 수익을 보장하지 않습니다. 투자 판단과 책임은 본인에게 있습니다.") 
