#!/usr/bin/env python3
"""
🌱 중·장기 텔레그램 알림 — 앱(app.py)의 '🌱 장기 투자' 탭과 같은 엔진으로 판정합니다.

  ① 보유 종목 (GitHub Secret 'HOLDINGS' 또는 PC의 alerts/holdings.txt) — 매매일지 '설정·통계'의 중·장기 규칙 그대로
     · 전고점을 종가로 돌파 → 절반 매도 + 나머지는 전고점에 스탑로스 (1주면 돌파 때 직접 결정)
     · 절반 판 뒤(보유 목록에 '절반' 표시) 종가가 전고점 아래로 → 남은 수량 매도
     · 바닥 이탈 손절은 없음 (규칙) — 바닥 분석 상태는 참고로만 붙임
  ② 새 매수 타점 — 바닥 분석이 '✅ 분할 매수 유효'로 새로 바뀐 종목 + 가치 점수
     · 대상: 앱의 full_universe() 목록 = 바닥 흔적 찾기와 같음 (섹터당 최대 10개) + watch.txt (--basic 이면 앱 기본 종목만)
     · ETF·코인·보유 종목은 빠짐

  ③ 국내 공시 점검 — 메시지에 나오는 국내 종목·국내 보유 종목의 최근 90일 DART 공시 (표시만, 판정에는 안 씀 · dart_check.py)
     · 국내 보유 종목에 새 ⛔ 공시가 뜨면 다른 변화가 없어도 보냄 (같은 공시는 한 번만, 정정 공시도 다시 안 보냄)

  ④ 뉴스 점검 — 메시지에 나오는 매수 타점·보유 종목의 최근 30일 뉴스를 제미나이로 요약해 따로 보냄 (표시만 · news_check.py)

  · 가치 등급 🟠·🔴 종목만 새로 뜬 날은 보내지 않고 상태에만 기록합니다 (개수는 주간 요약에만).
    메시지에 이름이 나온 적 없는 🟠·🔴 종목은 '신호 꺼짐'에도 나오지 않습니다.
  · 바뀐 것이 있을 때만 보냅니다 (상태는 alerts/lt_state.json에 암호 지문으로만 저장). 월요일 아침엔 바뀐 것이 없어도 주간 요약을 보냅니다.
  · 하루 한 번, 아침(06:37 KST · 미국장 마감 후)에 돌리면 국내·미국 모두 전날 마감 봉 기준이 됩니다.

  · 개인정보: 저장소가 공개라 Actions 로그에는 성공·실패만 남깁니다. 보유 종목·평단·수량·메시지는 로그에도 상태 파일에도 안 남깁니다.

환경 변수: TELEGRAM_TOKEN (봇 토큰) · TELEGRAM_CHAT_ID (내 채팅 ID) · HOLDINGS (보유 목록, 없으면 holdings.txt)
          DART_API_KEY (국내 공시 점검, 없으면 '공시 확인 안 됨'으로 표시)
          GEMINI_API_KEY (뉴스 점검, 없으면 '뉴스 확인 안 됨'으로 표시) — 값은 파일에 적지 마세요
보유 목록 한 줄: 티커  첫매수일  평단  수량  [기준전고점|자동]  [절반]   예) AAPL 2026-01-02 200 3 자동
실행:
  python alerts/lt_alert.py --dry-run          # 보내지 않고 화면에만 (상태도 저장 안 함)
  python alerts/lt_alert.py --always           # 바뀐 게 없어도 요약 보내기
  python alerts/lt_alert.py --basic            # 앱 기본 종목만 (빠름)
  python alerts/lt_alert.py --chat-id          # 내 채팅 ID 확인
"""
import argparse, contextlib, functools, hashlib, hmac, html, itertools, json, logging, os, re, secrets, sys, time, types
from datetime import datetime, timedelta, timezone

import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from telegram_alert import load_engine, tg_send, tg_chat_id, MAX_LEN  # noqa: E402  (앱 엔진 불러오기·전송은 기존 코드 재사용)
from dart_check import DartChecker  # noqa: E402
from news_check import NewsChecker, MAX_CALLS as NEWS_CALLS  # noqa: E402

KST = timezone(timedelta(hours=9))
STATE_FILE = os.path.join(HERE, "lt_state.json")
MAX_BUY_LINES = 7                  # 매수 타점은 최대 이 개수까지 (가치 점수 높은 순)
MAX_PER_SECTOR = 2                 # 같은 섹터는 최대 이 개수까지
COUNT_ONLY = ("🟠", "🔴")          # 이 가치 등급은 이름 없이 주간 요약에 개수만 표시 (평일엔 알리지 않음)
STATE_SLOTS = 600                  # 상태 파일의 지문 개수를 항상 이 배수로 채움 (개수로도 보유 수를 짐작하지 못하게)
MIN_PRICE_RATIO = 0.5              # 가격을 이 비율도 못 받으면 실패로 끝냄 (잘못된 '신호 없음' 방지)
DISC_SLOTS = 200                   # 알린 공시의 지문 개수를 항상 이 배수로 채움
DISC_KEEP = 90                     # 조회 실패 때 이어 두는 이전 공시 지문 묶음의 최대 개수 (공시 조회 기간 90일보다 오래 감)
MAX_NEW_DISC = 10                  # 새 심각 공시는 종목당 최대 이 개수까지 표시
HOLD_CODES = ("nodata", "nopeak", "stop", "hold_half", "breakout", "below")
VALUE_CHECK_MAX = 60               # 가치 점수를 조회할 최대 종목 수 (넘으면 국내·미국을 번갈아 조회)


# ───────────────────────── 엔진 ─────────────────────────
def load_lt(app_path):
    """app.py 안에 내장된 장기 투자 엔진(_LT_SRC)을 꺼내서 모듈로 만듦"""
    src = open(app_path, encoding="utf-8").read()
    i = src.index("_LT_SRC = r'''") + len("_LT_SRC = r'''")
    j = src.index("'''", i)
    mod = types.ModuleType("longterm_alert")
    mod.__file__ = os.path.abspath(app_path)
    exec(compile(src[i:j], "longterm(app 내장)", "exec"), mod.__dict__)
    return mod


def cur_of(t):
    return "KRW" if str(t).upper().endswith((".KS", ".KQ")) else "USD"


def short(t):
    return str(t).replace(".KS", "").replace(".KQ", "")


# ───────────────────────── 종목 목록 ─────────────────────────
def build_universe(ns, wide=True, extra=()):
    """{티커: (이름, 섹터)} — ETF·코인 제외. wide면 앱의 full_universe() (바닥 흔적 찾기와 같은 목록)"""
    uni, notes = {}, []
    if wide:
        ns["_try_list"] = functools.lru_cache(None)(ns["_try_list"])     # 같은 목록을 두 번 받지 않게
        groups = ns["full_universe"]()
        notes = [ns["kospi200_list"]()[1], ns["sp500_list"]()[1]]
    else:
        groups = ns["SCREEN_UNIVERSE"]
    for mk, g in groups.items():
        if not mk.startswith(("🇰🇷", "🇺🇸")):
            continue
        for sec, items in g.items():
            if sec.startswith("ETF"):
                continue
            for t, n in items:
                uni.setdefault(t, (n, sec))
    notes.insert(0, f"{'앱 목록' if wide else '앱 기본'} {len(uni)}종목")
    for t in extra:
        uni.setdefault(t, (t, ""))
    return uni, notes


def read_watch(path):
    out = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if line:
                out.append(line.split()[0].upper())
    return out


# ───────────────────────── 보유 종목 ─────────────────────────
def holdings_text(path):
    """HOLDINGS 환경 변수(GitHub Secret)가 먼저, 없으면 PC의 holdings.txt"""
    env = os.environ.get("HOLDINGS", "")
    if env.strip():
        return env
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    return ""


def read_holdings(text):
    """티커  첫매수일  평단  수량  [기준전고점|자동]  [절반] → (보유 목록, 형식이 틀린 줄 번호)"""
    out, bad = [], []
    for no, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        memo = raw.split("#", 1)[1].strip() if "#" in raw else ""
        p = raw.split("#", 1)[0].split()
        if not p:
            continue
        try:
            h = dict(ticker=p[0].upper(), date=pd.Timestamp(p[1]), avg=(None if p[2] in ("-", "?") else float(p[2].replace(",", ""))),
                     qty=float(p[3]) if len(p) > 3 else None, peak=None, half=False, memo=memo)
            for x in p[4:]:
                if x in ("절반", "half"):
                    h["half"] = True
                elif x not in ("자동", "auto", "-"):
                    h["peak"] = float(x.replace(",", ""))
            out.append(h)
        except Exception:
            bad.append(no)                 # 내용은 출력하지 않고 줄 번호만 텔레그램으로 알림
    return out, bad


def auto_peak(daily, buy_date):
    """기준 전고점을 안 적었을 때: 첫 매수일 이전 1년 고가 중 최고 (상장 1년 미만이면 상장 후 최고)"""
    d = daily[(daily.index < buy_date) & (daily.index >= buy_date - pd.DateOffset(years=1))]
    return float(d["High"].max()) if len(d) else None


def check_holding(LT, h, daily, name):
    """→ (상태 코드, 한 줄 문구)"""
    t, cur = h["ticker"], cur_of(h["ticker"])
    d = LT._drop_today(daily, t)
    if not len(d):
        return "nodata", f"• {name}: 가격 자료 없음"
    c = float(d["Close"].iloc[-1])
    peak, src = h["peak"], ""
    if peak is None:
        peak, src = auto_peak(d, h["date"]), " (자동: 매수 전 1년 최고가)"
    fp = lambda v: LT.fmt_px(v, cur)
    pnl = f" (평단 대비 {(c / h['avg'] - 1) * 100:+.1f}%)" if h["avg"] else ""
    base = f"<b>{html.escape(name)}</b> 종가 {fp(c)}{pnl}"
    if peak is None:
        return "nopeak", f"• {base}\n   기준 전고점이 없어요 — 보유 목록에 적어 주세요"
    gap = (peak / c - 1) * 100
    q = h["qty"]
    if h["half"]:
        if c < peak:
            return "stop", (f"🔴 {base}\n   전고점 {fp(peak)} 아래로 마감 → <b>남은 {q:g}주 스탑 매도</b>" if q else
                            f"🔴 {base}\n   전고점 {fp(peak)} 아래로 마감 → <b>남은 수량 스탑 매도</b>") + \
                   "\n   (팔았으면 보유 목록에서 줄 지우기)"
        return "hold_half", f"🟢 {base}\n   절반 매도 완료 · 나머지는 전고점 {fp(peak)} 스탑로스 유지 (여유 {-gap:.1f}%)"
    if c > peak:
        if q is not None and q < 2:
            act = f"1주라 절반이 안 돼요 → 지금 결정: 전량 매도 또는 전고점 {fp(peak)}에 스탑로스 걸고 보유"
        else:
            half = int(q // 2) if q else None
            act = (f"<b>{half}주 매도</b> (절반) + 남은 {q - half:g}주는 전고점 {fp(peak)}에 스탑로스" if half
                   else f"<b>절반 매도</b> + 나머지는 전고점 {fp(peak)}에 스탑로스")
        return "breakout", f"🚀 {base}\n   전고점 {fp(peak)}{src} 돌파 마감 → {act}\n   (절반 팔았으면 보유 목록 줄 끝에 '절반' 추가)"
    return "below", f"⏳ {base}\n   전고점 {fp(peak)}{src}까지 +{gap:.1f}% — 그때까지 보유 (바닥 이탈 손절 없음)"


# ───────────────────────── 가격·판정 ─────────────────────────
def load_daily(tickers, chunk=20):
    """6년 일봉을 20개씩 묶어 받기 → {티커: DataFrame(Open,High,Low,Close,Volume)}"""
    import yfinance as yf
    out, tick = {}, list(tickers)
    for i in range(0, len(tick), chunk):
        part = tick[i:i + chunk]
        try:
            big = yf.download(part, period="6y", interval="1d", group_by="ticker", auto_adjust=False,
                              progress=False, threads=True, timeout=30)
        except Exception as e:
            print(f"  ⚠️ 가격 조회 실패 {len(part)}종목 ({type(e).__name__})")
            continue
        for t in part:
            try:
                d = big[t] if isinstance(big.columns, pd.MultiIndex) else big
                d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                if getattr(d.index, "tz", None) is not None:
                    d.index = d.index.tz_localize(None)
                if len(d):
                    out[t] = d
            except Exception:
                pass
        if i and i % 200 == 0:
            print(f"  가격 {i}/{len(tick)}", flush=True)
    return out


def value_of(LT, t):
    """가치 점수 (🌱 탭과 같은 엔진) → (이모지, 점수, 문구) / 실패하면 None"""
    try:
        import yfinance as yf
        r = LT.evaluate(LT.fetch(t, yf))
        sc = r.get("score")
        return r["verdict"], (None if sc is None else int(round(sc))), r["verdict_text"].split(" — ")[0]
    except Exception:
        return None


def company_name(t):
    """앱 목록에 없는 종목의 공개된 회사 이름 (보유 목록의 메모는 개인 내용일 수 있어 밖으로 보내지 않음)"""
    try:
        import yfinance as yf
        return str(yf.Ticker(t).info.get("shortName") or t)
    except Exception:
        return t


def earn_line(ns, t):
    """다음 실적 발표일 한 줄 (표시 전용 · 앱의 장기 투자 탭과 같은 함수). 코인은 빈칸"""
    if str(t).upper().endswith(("-USD", "-KRW")):
        return ""
    try:
        import yfinance as yf
        cal = yf.Ticker(t).calendar
    except Exception:
        cal = None
    return f"\n   📅 {ns['earnings_label'](cal, t)}"


def value_order(tickers):
    """가치 점수 조회 순서: 한도를 넘으면 국내·미국을 번갈아 (한쪽만 조회되지 않게)"""
    ts = list(tickers)
    if len(ts) <= VALUE_CHECK_MAX:
        return ts
    kr, us = [t for t in ts if cur_of(t) == "KRW"], [t for t in ts if cur_of(t) != "KRW"]
    return [t for pair in itertools.zip_longest(kr, us) for t in pair if t is not None][:VALUE_CHECK_MAX]


def scan_bottoms(LT, prices, uni):
    """바닥 분석 → {티커: dict(buy, overall, zone, dd)}"""
    out = {}
    for t, d in prices.items():
        if t not in uni or len(d) < 260:
            continue
        try:
            ba = LT.bottom_analysis({"ohlcv": d, "ticker": t})
            if not ba.get("ok"):
                continue
            pk = LT.peak_info({"ohlcv": d, "ticker": t})
            z = None
            if ba.get("zones"):
                r1 = ba["zones"]["rows"][0]
                z = (r1[1], r1[2], ba["zones"]["fail"])
            out[t] = dict(buy=bool(ba["buy"]), overall=ba["overall"], zone=z,
                          dd=(pk["dd52"] if pk else None), asof=str(pd.Timestamp(ba["asof"]).date()))
        except Exception:
            pass
    return out


# ───────────────────────── 메시지 ─────────────────────────
def split_blocks(text):
    """빈 줄로 나눈 덩어리. 한 메시지보다 긴 덩어리는 종목 사이에서 더 나눔 (들여쓴 줄은 앞 종목에 붙여 둠)"""
    for block in text.split("\n\n"):
        part = ""
        for item in re.split(r"\n(?! )", block):
            if part and len(part) + len(item) + 1 > MAX_LEN:
                yield part
                part = item
            else:
                part = (part + "\n" + item) if part else item
        yield part


def pick_buys(tickers, values, sector_of):
    """메시지에 자세히 보여 줄 매수 타점 고르기 (표시용 · 판정은 그대로)
    → (보여 줄 티커, {등급: 개수}, {섹터: 섹터 한도로 뺀 개수}, 최대 개수를 넘어 뺀 개수)"""
    def key(t):                                          # 점수 높은 순. 보류(⚪)·조회 실패는 뒤로
        v = values.get(t)
        known = bool(v) and v[0] != "⚪" and v[1] is not None
        return (not known, -v[1] if known else 0)
    show, low, sectors, over, used = [], {}, {}, 0, {}
    for t in sorted(tickers, key=key):
        v, sec = values.get(t), sector_of(t)
        if v and v[0] in COUNT_ONLY:
            low[v[0]] = low.get(v[0], 0) + 1
        elif sec not in ("", "기타") and used.get(sec, 0) >= MAX_PER_SECTOR:      # 섹터를 모르는 종목끼리는 묶지 않음
            sectors[sec] = sectors.get(sec, 0) + 1
        elif len(show) >= MAX_BUY_LINES:
            over += 1
        else:
            show.append(t)
            used[sec] = used.get(sec, 0) + 1
    return show, low, sectors, over


def build_messages(LT, now, uni, notes, hold_lines, hold_events, new_buys, gone, all_buys, values, weekly, n_scan, earn=lambda t: "", dart=None, new_disc=()):
    head = f"🌱 <b>중·장기 알림</b> · {now:%m/%d %H:%M} KST" + (" · 주간 요약" if weekly else "")
    L = [head, ""]
    disc = dart.line if dart else (lambda t: "")         # 국내 공시 (표시 전용)
    if new_disc:
        L.append("<b>🚨 새로 확인된 심각 공시 (보유 종목)</b>")
        for t, hits in new_disc:
            L.append(f"⛔ <b>{html.escape(uni.get(t, (t,))[0])}</b> ({short(t)})" + "".join(dart.link(h) for h in hits[:MAX_NEW_DISC])
                     + (f"\n   … 외 {len(hits) - MAX_NEW_DISC}건" if len(hits) > MAX_NEW_DISC else ""))
        L.append("")
    if hold_lines:
        L.append("<b>📦 보유 종목</b>" + ("" if weekly or not hold_events else " — 변화 있음"))
        L += [line + (earn(t) + disc(t) if t else "") for t, line in hold_lines]
        L.append("")

    def buy_line(t):
        nm, sec = uni.get(t, (t, ""))
        info = all_buys[t]
        cur = cur_of(t)
        v = values.get(t)
        vtxt = f"가치 {v[0]} {v[1]}점 {v[2]}" if v and v[1] is not None else (f"가치 {v[0]} {v[2]}" if v else "가치 점수 조회 실패" if t in values else "가치 점수 조회 안 함 (한도 초과)")
        dd = f" · 고점 대비 {info['dd']:+.0f}%" if info.get("dd") is not None else ""
        z = info.get("zone")
        ztxt = f"\n   1차 구간 {LT.fmt_px(z[0], cur)}~{LT.fmt_px(z[1], cur)} · 바닥 {LT.fmt_px(z[2], cur)}" if z else ""
        return f"• <b>{html.escape(nm)}</b> ({short(t)}){(' · ' + html.escape(sec)) if sec else ''}{dd}\n   {vtxt}{ztxt}{earn(t)}{disc(t)}"

    buys = list(all_buys) if weekly else list(new_buys)
    show, low, sectors, over = pick_buys(buys, values, lambda t: uni.get(t, (t, ""))[1])
    title = "📉→✅ 분할 매수 유효 종목 (전체)" if weekly else "🆕 새 매수 타점 (바닥 분석 ✅ 로 바뀜)"
    if buys:
        L.append(f"<b>{title}</b> {len(buys)}개")
        L += [buy_line(t) for t in show]
        if sectors:
            L.append("➕ 같은 섹터 더: " + html.escape(" · ".join(f"{sec} {n}개" for sec, n in sectors.items())))
        if over:
            L.append(f"➕ 그 밖에 {over}개")
        if low:
            L.append("가치 점수 낮음: " + " · ".join(f"{g} {low[g]}개" for g in COUNT_ONLY if g in low))
        L.append("")
    elif weekly:
        L += ["<b>📉→✅ 분할 매수 유효 종목</b>: 지금은 없어요", ""]
    if gone and not weekly:
        names = [f"{uni.get(t, (t,))[0]}({short(t)})" for t in sorted(gone)][:10]
        L += [f"➖ 신호 꺼짐: {html.escape(', '.join(names))}" + (" 외" if len(gone) > 10 else ""), ""]
    if weekly:                                           # 자세한 설명은 주간 요약에만
        L.append(f"<i>대상 {n_scan}종목 · {html.escape(' / '.join(notes))}</i>")
        if hold_lines or show:
            L.append("<i>실적일은 야후 예상일이라 바뀔 수 있어요 (미국은 현지 날짜). 국내는 잠정실적이 더 일찍 나올 수 있어요.</i>")
        if dart and dart.note():
            L.append(f"<i>{html.escape(dart.note())}</i>")
        L.append("<i>바닥 분석 ✅ = 🌱 장기 투자 탭의 '분할 매수 유효' · 가치 점수는 판단 보조이며 백테스트로 검증된 신호가 아닙니다.</i>")
    L.append("<i>참고용 · 주문 전 앱에서 확인</i>")
    return pack_messages("\n".join(L))


def pack_messages(text):
    """긴 글을 텔레그램 한 메시지 길이에 맞게 나눔"""
    msgs, cur = [], ""
    for block in split_blocks(text):
        if len(cur) + len(block) + 2 > MAX_LEN:
            msgs.append(cur)
            cur = ""
        cur = (cur + "\n\n" + block) if cur else block
    if cur:
        msgs.append(cur)
    return msgs


# ───────────────────────── 실행 ─────────────────────────
def load_state(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return {}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)                  # 쓰다가 멈춰도 이전 상태가 깨지지 않게


def fingerprint(key, salt, item):
    """비밀 열쇠(봇 토큰)로 만든 지문 — 열쇠 없이는 어떤 종목인지 되돌리거나 맞춰 볼 수 없음"""
    return hmac.new(key.encode(), f"{salt}|{item}".encode(), hashlib.sha256).hexdigest()[:32]


def pack_state(key, items, slots=STATE_SLOTS):
    """상태 → 섞인 지문 목록. 빈자리는 난수로 채우고, 실행마다 salt가 달라 이전 상태와 비교할 수도 없음"""
    salt = secrets.token_hex(16)
    marks = [fingerprint(key, salt, x) for x in items]
    marks += [secrets.token_hex(16) for _ in range(-len(marks) % slots)]
    return dict(v=1, salt=salt, marks=sorted(marks))


def disc_items(t, hit):
    """공시 하나를 기억하는 이름 2개: 접수번호, 종목+제목('[기재정정]' 같은 머리말 제외)"""
    return f"disc|{hit[3]}", f"disc-title|{t}|{re.sub(r'^(\[[^]]*\]\s*)+', '', hit[2])}"


def check_disclosures(key, old, tickers, dart):
    """국내 보유 종목의 ⛔ 공시 중 아직 안 알린 것 → ([(티커, [공시])], 저장할 지문 묶음)
    지문만으로는 어떤 공시인지 되돌릴 수 없으므로, 조회에 실패한 종목이 있으면 이전 묶음을 그대로 이어 둠 (다음에 또 알리지 않게)"""
    seen = lambda item: any(fingerprint(key, o["salt"], item) in o["marks"] for o in old)  # noqa: E731
    new, items, listed, failed = [], [], set(), False
    for t in tickers:
        hits = dart.serious(t)
        if hits is None:
            failed = True
            continue
        fresh = []
        for h in hits:
            no, title = disc_items(t, h)
            items += [no, title]
            known = seen(no) or (h[2].startswith("[") and seen(title))      # 정정 공시는 접수번호가 새로 나오므로 제목으로 확인
            if not known and h[3] not in listed:
                listed.add(h[3])
                fresh.append(h)
        if fresh:
            new.append((t, fresh))
    keep = [pack_state(key, items or [secrets.token_hex(16)], DISC_SLOTS)]      # 심각 공시가 없어도 같은 개수로 채움 (있는지 짐작하지 못하게)
    return new, (old + keep)[-DISC_KEEP:] if failed else keep


def drop_quiet(gone, told, low, grade_of):
    """'신호 꺼짐'에서 뺄 종목 빼기: 메시지에 이름이 나온 적 없고 가치 등급이 🟠·🔴 인 종목
    기록이 없으면 (예전 상태 파일, 섹터·개수 한도로 이름이 빠진 종목) 지금 등급으로 확인"""
    out = []
    for i, t in enumerate(gone):
        if t not in told:
            if t in low:
                continue
            v = grade_of(t) if i < VALUE_CHECK_MAX else None
            if v and v[0] in COUNT_ONLY:
                continue
        out.append(t)
    return out


def news_reserver(path, key, day):
    """제미나이 호출을 하루 NEWS_CALLS회로 묶음. 부르기 전에 상태 파일에 지문으로 먼저 적음 (같은 날 다시 실행해도 이어서 셈)"""
    item = lambda i: f"news|{day}|{i}"  # noqa: E731

    def reserve():
        state = load_state(path)
        old = state.get("news") or {}
        used = sum(fingerprint(key, old.get("salt", ""), item(i)) in old.get("marks", []) for i in range(NEWS_CALLS))
        if used >= NEWS_CALLS:
            return False
        state["news"] = pack_state(key, [item(i) for i in range(used + 1)], NEWS_CALLS)
        save_state(path, state)
        return True
    return reserve


def send_news(a, now, token, chat, skey, uni, public, shown, held, news=None):
    """매수 타점 먼저, 그다음 보유 종목(변화 있는 것부터) 순으로 하루 한도까지. 밖으로는 회사 이름과 티커만 나감"""
    if a.dry_run and news is None:         # 상태를 저장하지 않아 하루 횟수를 셀 수 없으므로 부르지 않음
        print("\n(미리보기에서는 제미나이 뉴스 점검을 하지 않습니다)")
        return []
    ts = list(dict.fromkeys(list(shown) + list(held)))
    ts = sorted(ts[:NEWS_CALLS]) + ts[NEWS_CALLS:]       # 묻는 순서로 보유 종목을 짐작하지 못하게 섞음
    named = [(uni[t][0] if t in public and uni[t][0] != t else company_name(t), t) for t in ts]
    text = (news or NewsChecker(now)).text(named, (lambda: True) if a.dry_run else news_reserver(a.state, skey, f"{now:%Y-%m-%d}"))
    msgs = pack_messages(text) if text else []
    for m in msgs:
        if a.dry_run:
            print("\n" + m)
        else:
            tg_send(token, chat, m)
            time.sleep(1)
    return msgs


def in_ci():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def main(argv=None, price_loader=None, value_loader=None, dart=None, news=None):
    ap = argparse.ArgumentParser(description="🌱 중·장기 텔레그램 알림")
    ap.add_argument("--app", default=os.path.join(HERE, "..", "app.py"))
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 화면에만 (상태 저장 안 함)")
    ap.add_argument("--always", action="store_true", help="바뀐 게 없어도 요약 보내기")
    ap.add_argument("--basic", action="store_true", help="앱 기본 종목만 (S&P500·코스피200 추가 종목 제외)")
    ap.add_argument("--chat-id", action="store_true", help="내 채팅 ID 확인")
    ap.add_argument("--holdings", default=os.path.join(HERE, "holdings.txt"))
    ap.add_argument("--watch", default=os.path.join(HERE, "watch.txt"), help="추가로 볼 종목 (한 줄에 티커 하나)")
    ap.add_argument("--state", default=STATE_FILE)
    a = ap.parse_args(argv)
    token, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if a.chat_id:
        if not token:
            sys.exit("TELEGRAM_TOKEN 환경 변수가 없습니다.")
        return tg_chat_id(token)
    if not a.dry_run and not (token and chat):
        sys.exit("TELEGRAM_TOKEN · TELEGRAM_CHAT_ID 환경 변수가 필요합니다 (먼저 --dry-run 으로 확인해 보세요).")
    if not os.path.exists(a.app):
        alt = os.path.join(HERE, "..", "app_legacy.py")
        if not os.path.exists(alt):
            sys.exit(f"앱 파일을 찾지 못했습니다: {a.app}")
        a.app = alt
    now = datetime.now(KST)
    print(f"🌱 중·장기 판정 시작 · {now:%Y-%m-%d %H:%M} KST")
    ns = load_engine(a.app)
    LT = load_lt(a.app)
    print(f"앱 {ns.get('APP_VERSION', '?')[:40]} · 엔진 {LT.VERSION[:30]}")

    holds, bad_lines = read_holdings(holdings_text(a.holdings))
    held = {h["ticker"] for h in holds}
    uni, notes = build_universe(ns, wide=not a.basic, extra=read_watch(a.watch))
    public = set(uni)                      # 앱 목록에 있는 종목 (보유 종목을 더하기 전)
    for h in holds:
        uni.setdefault(h["ticker"], (h["memo"].split("(")[0].strip() or h["ticker"], ""))
    print(f"대상 {len(uni)}종목 ({' / '.join(notes)})")
    t0 = time.time()
    prices = (price_loader or load_daily)(list(uni))
    print(f"가격 {len(prices)}/{len(uni)}종목 ({time.time() - t0:.0f}초)")
    if len(prices) < len(uni) * MIN_PRICE_RATIO:
        sys.exit("가격을 절반도 받지 못해 중단합니다 (상태는 그대로 둠).")

    # ① 보유 종목
    state = load_state(a.state)
    marks, salt, skey = set(state.get("marks", [])), state.get("salt", ""), token or "dry-run"
    seen = lambda item: fingerprint(skey, salt, item) in marks  # noqa: E731
    prev_hold = {}
    for h in holds:
        for k in (f"{c}|{half}" for c in HOLD_CODES for half in (False, True)):
            if seen(f"hold|{h['ticker']}|{k}"):
                prev_hold[h["ticker"]] = k
    hold_lines, hold_now, hold_events = [], {}, []
    if bad_lines:
        hold_lines.append((None, f"⚠️ 보유 목록 {', '.join(map(str, bad_lines))}번째 줄 형식 확인 (티커 첫매수일 평단 수량 [전고점] [절반])"))
    for h in holds:
        t = h["ticker"]
        nm = uni.get(t, (t,))[0]
        if t not in prices:
            hold_lines.append((t, f"• {html.escape(nm)}: 가격 자료를 받지 못했어요"))
            if t in prev_hold:                 # 하루 조회 실패로 같은 알림이 반복되지 않게 이전 상태 유지
                hold_now[t] = prev_hold[t]
            continue
        code, line = check_holding(LT, h, prices[t], nm)
        key = f"{code}|{h['half']}"
        hold_now[t] = key
        hold_lines.append((t, line))
        if (t in prev_hold and prev_hold[t] != key) or (t not in prev_hold and code in ("breakout", "stop")):
            hold_events.append(t)

    # ③ 국내 보유 종목의 새 ⛔ 공시 (알림을 보낼지에만 씀, 판정에는 안 씀)
    dart = dart or DartChecker(now)
    new_disc, disc_state = check_disclosures(skey, state.get("disc", []), [t for t in dict.fromkeys(h["ticker"] for h in holds) if cur_of(t) == "KRW"], dart)

    # ② 매수 타점
    scan = scan_bottoms(LT, prices, {t: uni[t] for t in public})
    prev_all = {t for t in public if seen(f"buy|{t}")}
    buys_now = {t for t, x in scan.items() if x["buy"]} | {t for t in prev_all if t not in scan}     # 조회 실패 종목은 이전 상태 유지
    bot = {t: x for t, x in scan.items() if t not in held}
    all_buys = {t: x for t, x in bot.items() if x["buy"]}
    prev_buys = prev_all - held
    new_buys = [t for t in all_buys if t not in prev_buys]
    gone = [t for t in prev_buys if t in bot and t not in all_buys]
    weekly = a.always or now.weekday() == 0
    want = (list(all_buys) if weekly else new_buys)
    values, grade_of = {}, value_loader or (lambda x: value_of(LT, x))
    for t in value_order(want):
        values[t] = grade_of(t)
    told, low = {t for t in public if seen(f"told|{t}")}, {t for t in public if seen(f"low|{t}")}     # 이름을 알린 종목, 🟠·🔴 였던 종목
    if not weekly:                         # 주간 요약에는 '신호 꺼짐'이 없음
        gone = drop_quiet(gone, told, low, grade_of)
    print(f"바닥 분석 {len(bot)}종목 · 분할 매수 유효 {len(all_buys)} · 새로 {len(new_buys)} · 꺼짐 {len(gone)} · 보유 변화 {len(hold_events)} · 새 심각 공시 {len(new_disc)}")

    if not weekly:                         # 🟠·🔴 는 평일에 알리지 않음. 상태(buys_now)에는 그대로 남아 다음 날 다시 잡히지 않음
        new_buys = [t for t in new_buys if not (values.get(t) and values[t][0] in COUNT_ONLY)]

    if not (weekly or new_buys or gone or hold_events or bad_lines or new_disc):
        print("바뀐 것이 없어 보내지 않습니다 (--always 로 강제 전송).")
        msgs, shown = [], []
    else:
        shown = pick_buys(list(all_buys) if weekly else new_buys, values, lambda t: uni.get(t, (t, ""))[1])[0]      # 메시지에 이름이 나오는 매수 타점
        msgs = build_messages(LT, now, uni, notes, hold_lines, hold_events, new_buys, gone, all_buys, values, weekly, len(bot) + len(held),
                              earn=functools.lru_cache(None)(lambda t: earn_line(ns, t)),      # 메시지에 나오는 종목만 조회
                              dart=dart, new_disc=new_disc)
    for m in msgs:
        if a.dry_run:
            print("\n" + m)
        else:
            tg_send(token, chat, m)
            time.sleep(1)
    if not a.dry_run:
        told |= set(shown)
        low = {t for t in buys_now if (values[t][0] in COUNT_ONLY if values.get(t) else t in low)}
        items = [f"buy|{t}" for t in buys_now] + [f"hold|{t}|{k}" for t, k in hold_now.items()]
        items += [f"told|{t}" for t in told & buys_now] + [f"low|{t}" for t in low]
        save_state(a.state, dict(pack_state(token, items), disc=disc_state, news=state.get("news") or pack_state(token, [secrets.token_hex(16)], NEWS_CALLS)))
        print(f"\n전송 {len(msgs)}개 · 상태 저장 ({os.path.basename(a.state)})")

    # ④ 뉴스 점검: 알림을 보내고 상태를 저장한 뒤에 따로 보냄 (여기서 무엇이 실패해도 알림에는 영향 없음)
    if msgs:
        try:
            msgs = msgs + send_news(a, now, token, chat, skey, uni, public, shown, hold_events + [t for t, _ in hold_lines if t], news)
        except Exception as e:             # 종류만 (문구에는 값이 섞일 수 있음)
            print(f"뉴스 점검 실패 ({type(e).__name__})")
    return msgs


def cli():
    """GitHub Actions에서는 모든 출력을 버리고 성공·실패만 남김 (공개 저장소라 로그를 누구나 볼 수 있음)"""
    if not in_ci():
        main()
        return
    logging.disable(logging.CRITICAL)          # yfinance 등이 티커를 로그에 적는 것도 막음
    fail = None
    with open(os.devnull, "w", encoding="utf-8") as dn, contextlib.redirect_stdout(dn), contextlib.redirect_stderr(dn):
        try:
            main()
        except SystemExit as e:                # 이 파일에 적어 둔 고정 문구만 나옴
            fail = str(e.code) if e.code else None
        except BaseException as e:             # 오류 문구에는 값이 섞일 수 있어 종류와 HTTP 번호만
            m = re.search(r"HTTP \d{3}", str(e))
            fail = type(e).__name__ + (f" ({m.group()})" if m else "")
    if fail:
        print(f"❌ 알림 실패: {fail}")
        sys.exit(1)
    print("✅ 정상 완료 (내용은 텔레그램에서만 확인)")


if __name__ == "__main__":
    cli()
