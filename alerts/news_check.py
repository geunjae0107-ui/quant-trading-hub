"""
📰 뉴스 점검 (제미나이 + Google 검색) — lt_alert.py가 알림을 보낸 뒤 따로 보내는 표시 전용 메시지.
매수 판정·가치 점수에는 쓰지 않습니다.

  · 키는 환경 변수 GEMINI_API_KEY(GitHub Secret)에서만 읽고 요청 머리글로만 보냅니다.
    통신 오류의 원문은 출력하거나 다시 던지지 않고, 아래의 고정 문구(NewsError)로만 바꿉니다.
  · 제미나이에는 회사 이름과 티커만 보냅니다 (보유 여부·수량·평단은 이 파일로 넘어오지도 않음).
  · 줄마다 검색 출처 링크가 있고 날짜가 최근 30일 안일 때만 보여 줍니다. 아니면 '뉴스 확인 안 됨'.
  · 어떤 오류가 나도 밖으로 예외를 던지지 않습니다.

API: https://ai.google.dev/gemini-api/docs/google-search (generateContent 방식)
"""
import html, os, re, time
from datetime import date, timedelta, timezone

MODEL = "gemini-2.5-flash-lite"    # ← 모델은 여기서만 바꿈 (Google 검색을 지원하는 모델이어야 함)
API = "https://generativelanguage.googleapis.com/v1beta/models/"
DAYS = 30                          # 최근 며칠 뉴스를 볼지
MAX_CALLS = 15                     # 하루 최대 호출 수 (실패한 호출도 셈, 다시 시도 안 함)
MAX_SECONDS = 300                  # 뉴스 조회 전체에 쓰는 최대 시간
MAX_FAILS = 3                      # 연속으로 이만큼 실패하면 나머지는 조회하지 않음
MAX_LEN_LINE = 200                 # 한 줄이 이보다 길면 형식이 틀린 것으로 보고 버림
MAX_SOURCES = 2                    # 한 줄에 붙일 최대 출처 수
MAX_SUGGEST = 5                    # Google 검색 제안 링크 최대 수
LABELS = ("하락 이유", "확인할 악재")
NONE = "뉴스 확인 안 됨"

# 지시를 어기고 주가·PER·목표가·매수매도 의견을 쓴 줄은 버림 ('공매도', '외국인 순매도' 같은 사실은 둠)
_NUM = r"\d[\d,.]*\s*(?:만\s*)?"
BANNED = re.compile(
    r"(?<![A-Za-z])(?:PER|PBR|P/E|EV/EBITDA|target price|price target|overweight|underweight|outperform)(?![A-Za-z])|주가수익비율|목표\s*(?:주)?가|투자\s*의견|투자\s*등급"
    r"|비중\s*(?:확대|축소)|(?:매수|매도)\s*(?:의견|추천|유지|등급|기회|시점|타이밍|권고|신호|하세요|해야)|(?:저가|분할|적극|강력)\s*(?:매수|매도)"
    r"|(?:주가|종가|시세|신저가|신고가|52주)[^,.;]{0,20}?\d[\d,.]*\s*(?:만\s*)?(?:원|달러|%|퍼센트)"
    rf"|(?:{_NUM}(?:원|달러)|\$\s*{_NUM})\s*(?:선|대)?\s*(?:아래|밑|이하)?\s*(?:까지|으로|로|에서|에|을|를)?\s*(?:하락|급락|떨어|마감|거래|붕괴|추락)", re.I)


class NewsError(Exception):
    """고정 문구만 담는 오류 (키·응답 내용이 섞이지 않음)"""


def make_prompt(name, ticker, start, end):
    who = f"{name} ({ticker})" if name and name != ticker else ticker
    return f"""Google 검색으로 다음 회사의 최근 뉴스를 찾아 주세요: {who}
기간: {start:%Y-%m-%d} ~ {end:%Y-%m-%d} 에 나온 뉴스만.

아래 두 줄만 한국어로 쓰세요. 다른 말은 쓰지 마세요.
{LABELS[0]}: [YYYY-MM-DD] 이 회사 주식이 약세인 이유로 보도된 사실 한 문장 (60자 이내)
{LABELS[1]}: [YYYY-MM-DD] 투자자가 더 확인해야 할 나쁜 소식 한 문장 (60자 이내)

규칙:
- 날짜는 근거가 된 뉴스의 보도 날짜입니다.
- 검색한 뉴스에 실제로 나온 내용만 쓰고, 추측하지 마세요. 다른 회사의 뉴스를 쓰지 마세요.
- 기간 안의 뉴스에서 찾지 못한 줄은 날짜 없이 '확인 안 됨'이라고만 쓰세요.
- 주가, 등락률, PER 같은 가치 지표, 목표가, 매수·매도 의견은 쓰지 마세요."""


def _int(x):
    return x if isinstance(x, int) and not isinstance(x, bool) else 0


def _span(raw, seg):
    """출처가 가리키는 위치 (바이트). 위치와 글이 어긋나면 글로 다시 찾고, 그래도 없으면 None"""
    s, e, text = _int(seg.get("startIndex")), _int(seg.get("endIndex")), str(seg.get("text") or "").encode()
    if text and raw[s:e] != text:
        s = raw.find(text)
        e = s + len(text)
        if s < 0:
            return None
    return (s, e) if e > s else None


def _link(uri, title):
    return f'<a href="{html.escape(uri, quote=True)}">{html.escape(title)}</a>'


def _ok_uri(u):
    return isinstance(u, str) and len(u) <= 1000 and re.fullmatch(r"https?://[^\s<>\"']+", u) is not None


def parse(js, start, end):
    """응답 → ({항목: (날짜, 글, [(주소, 제목)])}, [검색 제안 (주소, 검색어)]). 출처 없는 항목은 빠짐"""
    c = (js.get("candidates") or [{}])[0]
    if c.get("finishReason") != "STOP":
        raise NewsError("응답이 완성되지 않음")
    gm = c.get("groundingMetadata") or {}
    chunks, sups = gm.get("groundingChunks") or [], gm.get("groundingSupports") or []
    out = {}
    for pi, part in enumerate((c.get("content") or {}).get("parts") or []):
        text = part.get("text") or ""
        if part.get("thought") or not text:
            continue
        raw = text.encode()
        for m in re.finditer(r"[^\n]+", text):
            x = re.match(rf"\W*({'|'.join(LABELS)})\W*(\d{{4}})-(\d{{1,2}})-(\d{{1,2}})\W?\s*(.+)$", m.group())
            if not x or x.group(1) in out:
                continue
            body = x.group(5).replace("**", "").strip()
            try:
                day = date(*map(int, x.group(2, 3, 4)))
            except ValueError:
                continue
            if not (start <= day <= end) or len(body) > MAX_LEN_LINE or BANNED.search(body) or re.search(r"확인\s*안\s*됨", body):
                continue
            b0 = len(text[:m.start() + x.start(5)].encode())
            b1 = b0 + len(x.group(5).encode())
            src = []
            for s in sups:
                seg = s.get("segment") or {}
                sp = _span(raw, seg) if _int(seg.get("partIndex")) == pi else None
                if not sp or min(sp[1], b1) <= max(sp[0], b0):
                    continue
                for i in s.get("groundingChunkIndices") or []:
                    web = (chunks[i].get("web") or {}) if isinstance(i, int) and 0 <= i < len(chunks) else {}
                    if _ok_uri(web.get("uri")) and web["uri"] not in [u for u, _ in src]:
                        src.append((web["uri"], str(web.get("title") or "출처")[:40]))
            if src:
                out[x.group(1)] = (day, body, src[:MAX_SOURCES])
    sug = []
    for u, q in re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', str((gm.get("searchEntryPoint") or {}).get("renderedContent") or ""), re.S):
        u, q = html.unescape(u), html.unescape(re.sub(r"<[^>]+>", "", q)).strip()
        if q and _ok_uri(u) and re.match(r"https://([\w-]+\.)*google\.com/", u):
            sug.append((u, q[:60]))
    return out, sug[:MAX_SUGGEST]


class NewsChecker:
    """reserve(): 호출 1회를 기록하고 True, 하루 한도를 다 썼으면 False (기록은 lt_alert.py의 상태 파일)"""

    def __init__(self, now, key=None, post=None):
        self._key = (os.environ.get("GEMINI_API_KEY", "") if key is None else key).strip()
        self._post = post
        self.now, self.end = now, now.date()
        self.start = self.end - timedelta(days=DAYS)
        self.reason = ""                    # 마지막 실패 이유 (고정 문구)
        self._stop = False

    def __repr__(self):
        return "<NewsChecker>"

    def _ask(self, name, ticker):
        utc = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        body = dict(contents=[dict(role="user", parts=[dict(text=make_prompt(name, ticker, self.start, self.end))])],
                    tools=[dict(googleSearch=dict(timeRangeFilter=dict(startTime=utc(self.now - timedelta(days=DAYS)), endTime=utc(self.now))))],
                    generationConfig=dict(temperature=0, maxOutputTokens=2048))
        js, why = None, "연결 실패"
        try:
            post = self._post
            if post is None:
                import requests
                post = requests.post
            r = post(f"{API}{MODEL}:generateContent", json=body, headers={"x-goog-api-key": self._key}, timeout=(5, 40), allow_redirects=False)
            code = int(r.status_code)
            if code == 200:
                why = "응답 형식 오류"
                js = r.json()
            else:
                why = {400: "요청 또는 키 오류", 401: "키 오류", 403: "키 권한 없음", 404: "이 키로 쓸 수 없는 모델", 429: "무료 한도 초과"}.get(code, "제미나이 오류") + f" · HTTP {code}"
                self._stop = 400 <= code < 500          # 다음 종목도 똑같이 실패하므로 호출을 아낌
        except Exception:                   # 오류 원문은 버림
            js = None
        if not isinstance(js, dict):
            raise NewsError(why)            # except 밖에서 던져 원래 오류가 딸려 가지 않게 함
        return js

    def _item(self, name, ticker):
        found, sug = parse(self._ask(name, ticker), self.start, self.end)
        if not found:
            return None
        out = f"• <b>{html.escape(name)}</b> ({html.escape(ticker.replace('.KS', '').replace('.KQ', ''))})"
        for icon, lab in zip("📉⚠", LABELS):
            if lab in found:
                day, body, src = found[lab]
                out += f"\n   {icon} {lab} ({day:%m/%d}): {html.escape(body)} [" + " · ".join(_link(*s) for s in src) + "]"
            else:
                out += f"\n   {icon} {lab}: {NONE}"
        if sug:                             # Google 약관: 검색 결과를 보여 줄 때 검색 제안도 함께 표시
            out += "\n   🔎 Google 검색: " + " · ".join(_link(*s) for s in sug)
        return out

    def text(self, targets, reserve):
        """[(회사 이름, 티커)] → 텔레그램 문구 (대상이 없으면 빈칸). 예외를 던지지 않음"""
        items, none, fails, t0 = [], [], 0, time.monotonic()
        if not self._key:
            self.reason, self._stop = "GEMINI_API_KEY 없음", True
        for name, ticker in targets:
            got = None
            try:
                if not self._stop and time.monotonic() - t0 > MAX_SECONDS:
                    self.reason, self._stop = "조회 시간 초과", True
                if not self._stop and not reserve():
                    self.reason, self._stop = f"하루 한도 {MAX_CALLS}회를 다 씀", True
                if not self._stop:
                    got = self._item(name, ticker)
                    fails = 0
            except Exception as e:
                self.reason = str(e) if isinstance(e, NewsError) else "응답 형식 오류"
                fails += 1
                self._stop = self._stop or fails >= MAX_FAILS
            items.append(got) if got else none.append(name)
        if not (items or none):
            return ""
        L = [f"📰 <b>뉴스 점검</b> · 최근 {DAYS}일", "<i>AI 요약 · 틀릴 수 있음 (판정에는 반영 안 함)</i>", ""] + items
        if none:
            L.append(f"➖ {NONE}: " + html.escape(", ".join(none)))
        if self.reason:
            L.append(f"<i>조회 실패 이유: {html.escape(self.reason)}</i>")
        return "\n".join(L)
