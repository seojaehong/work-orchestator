#!/usr/bin/env python3
"""메일 적재 카드의 우선순위를 제목에서 산정한다 (2026-10-13 신설).

왜 만들었나.
2026-09-22 에 「메일은 과제가 아니라 알림이므로 P3」로 **전부 P3** 를 박았다.
공란이던 것을 고치려던 조치였는데, 반대 방향으로 과하게 갔다.
그 결과 **노동위원회 화해조서·감독관 시정지시·「긴급」이 붙은 자문 요청이
세금계산서 발행 알림과 같은 칸**에 있다. 우선순위로 거르면 급한 것이 묻힌다.

설계 — **올리는 규칙은 좁게, 내리는 규칙은 넓게.**
오탐이 섞이면 알림이 죽는다(26.10.13 서버1·서버2 합의). 그래서
  · P0/P1 은 **기관·사건번호·명시적 기한처럼 틀릴 수 없는 표지**에만 준다
  · 애매하면 P2 가 아니라 **P3 에 둔다** — 올려서 틀리는 것이 내려서 틀리는 것보다 비싸다
  · 단순 통지(영수증·세금계산서·CI 실패·회의록)는 P3 로 명시해 **왜 P3 인지 남긴다**

    python3 scripts/mail_card_triage.py            # 재분류 결과만 보여준다(쓰지 않음)
    python3 scripts/mail_card_triage.py --apply    # 노션에 반영한다
"""
import datetime, json, os, re, sys, urllib.request, collections

TOKEN = os.environ.get("NOTION_TOKEN", "")
DB = "d07cfce6-c552-41af-a3da-f79262c12678"
API = "https://api.notion.com/v1"
H = {"Authorization": f"Bearer {TOKEN}", "Notion-Version": "2022-06-28",
     "Content-Type": "application/json"}
MAIL_PREFIX = ("[Gmail]", "[Naver Works]", "[Hiworks]", "[네이버웍스]")

# ── 올리는 규칙 — 틀릴 수 없는 표지만 ──────────────────────────────
# P0: 국가기관이 보냈거나 사건번호가 박혀 있다. 놓치면 기한을 넘긴다.
P0 = [
    (r"지방노동위원회|중앙노동위원회|노동위원회", "노동위원회"),
    (r"\d{4}부해\d+|\d{4}부노\d+|\d{4}차별\d+", "사건번호"),
    (r"시정지시|시정명령|과태료 부과|출석요구|진정\s*사건", "감독관 처분"),
    (r"고용노동부[^ ]*지청|근로개선지도과|산재예방감독과|노동기준감독과", "감독관"),
]
# P1: 보낸 사람이 급하다고 명시했거나 날짜가 박힌 회신 요청이다.
P1 = [
    (r"\[긴급|/긴급\]|긴급\s*(검토|요청|문의)", "발신자가 긴급 표기"),
    (r"~\s*\d{1,2}/\d{1,2}\s*(회신|제출|신청)", "기한 명시"),
    (r"\d{1,2}월\s*\d{1,2}일까지|오늘까지|내일까지", "기한 명시"),
]
# ── 내리는 규칙 — 넓게 ────────────────────────────────────────────
NOISE = [
    (r"Run failed|PR run failed|workflow|Actions", "CI 알림"),
    (r"Meeting Notes:|recording failed", "자동 회의록"),
    (r"영수증|receipt|Invoice|Payment Successfully", "결제 통지"),
    (r"전자세금계산서를 발행|세금계산서 발행", "세금계산서 통지"),
    (r"공지사항|뉴스레터|초대합니다|안내드립니다|정책 변경 안내", "단순 공지"),
]

def classify(title: str):
    t = title
    for pat, why in P0:
        if re.search(pat, t): return "P0 즉시", why
    for pat, why in P1:
        if re.search(pat, t): return "P1 이번주", why
    for pat, why in NOISE:
        if re.search(pat, t): return "P3 언젠가", why
    return "P3 언젠가", "기본"

def post(path, payload, method="POST"):
    req = urllib.request.Request(f"{API}{path}", data=json.dumps(payload).encode(),
                                 headers=H, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def fetch_waiting():
    rows, cur = [], None
    while True:
        body = {"page_size": 100,
                "filter": {"property": "상태", "select": {"equals": "대기"}}}
        if cur: body["start_cursor"] = cur
        d = post(f"/databases/{DB}/query", body)
        for p in d["results"]:
            tp = p["properties"]["할 일"]["title"]
            title = "".join(x["plain_text"] for x in tp)
            if not title.startswith(MAIL_PREFIX): continue
            pri = (p["properties"].get("우선순위") or {}).get("select") or {}
            rows.append({"id": p["id"], "title": title, "pri": pri.get("name"),
                         "created": p["created_time"]})
        if not d.get("has_more"): break
        cur = d["next_cursor"]
    return rows

# ── 중복 — Hiworks 와 Naver Works 가 같은 메일을 두 번 넣는다 ──────────
# Hiworks 쪽은 **제목이 잘려서** 들어온다(실측). 그래서 남기는 건 Naver Works 쪽이고
# Hiworks 사본을 폐기한다. 지우지 않는다 — 상태만 바꾼다(되돌릴 수 있게).
def dup_hiworks(rows):
    def subj(t):
        rest = t.split('] ', 1)[1] if '] ' in t else t
        return re.sub(r'[\s"\']', '', rest.split(': ', 1)[1] if ': ' in rest else rest)
    def ts(c): return datetime.datetime.fromisoformat(c.replace('Z', '+00:00'))
    hi = [r for r in rows if r['title'].startswith('[Hiworks]')]
    nw = [r for r in rows if r['title'].startswith('[Naver Works]')]
    out = []
    for h in hi:
        hs = subj(h['title'])
        if not hs: continue
        for n in nw:
            if abs((ts(h['created']) - ts(n['created'])).total_seconds()) <= 180 \
               and subj(n['title']).startswith(hs[:min(len(hs), 14)]):
                out.append((h, n)); break
    return out


def main():
    if not TOKEN: sys.exit("NOTION_TOKEN 이 없다")
    apply = "--apply" in sys.argv
    rows = fetch_waiting()
    changed, why_count = [], collections.Counter()
    for r in rows:
        new, why = classify(r["title"])
        why_count[f"{new} · {why}"] += 1
        if new != r["pri"]: changed.append((r, new, why))
    print(f"대기 메일 카드 {len(rows)}건 · 바뀌는 것 {len(changed)}건\n")
    for k, n in sorted(why_count.items()):
        print(f"  {k:28} {n}건")
    print()
    for r, new, why in changed:
        print(f"  {r['pri']} → {new:8} [{why}] {r['title'][:72]}")
    dups = dup_hiworks(rows)
    print(f"\n[중복] Hiworks 사본 {len(dups)}건 — Naver Works 쪽이 제목이 온전해 그쪽을 남긴다")
    for h, n in dups[:6]:
        print(f"  폐기 {h['title'][:52]}\n   남김 {n['title'][:52]}")
    if not apply:
        print("\n(--apply 를 붙이면 반영한다)")
        return
    ok = 0
    for r, new, _ in changed:
        post(f"/pages/{r['id']}", {"properties": {"우선순위": {"select": {"name": new}}}}, "PATCH")
        ok += 1
    dok = 0
    for h, _ in dups:
        post(f"/pages/{h['id']}", {"properties": {"상태": {"select": {"name": "폐기"}}}}, "PATCH")
        dok += 1
    print(f"\n우선순위 {ok}/{len(changed)}건 · 중복 폐기 {dok}/{len(dups)}건")

if __name__ == "__main__":
    main()
