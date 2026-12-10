#!/usr/bin/env python3
"""
pre_publish_gate.py — 블로그 발행 직전 강제 게이트
사용법:
  python3 pre_publish_gate.py <draft.json>     # 파일 입력
  cat draft.json | python3 pre_publish_gate.py - # stdin

draft.json 필수 필드:
  slug, title, content (HTML), seo_description, category

8가지 차단 룰 (하나라도 FAIL이면 exit 1, 모두 PASS면 exit 0):
  1. content 텍스트 길이 ≥ 2,500자 (HTML 태그 제거)
  2. content에 <p> 또는 <h2> 포함 (HTML 변환됨)
  3. raw 마크다운 잔존 안 함 (^# , ^## , **...**, ```)
  4. seo_description 140~155자
  5. slug prefix 강제 (labor-/news-/case-/guide-/daily-)
  6. <h3>Q. 또는 <h3>Q1. 등 Q&A 섹션 포함
  7. <!-- faq_data [...] --> 주석 포함
  8. 금지 헤더 없음 (도입부/본론/결론을 단독 헤더로)

뉴스브리핑(daily-)은 글자수 1,500자 + 일부 룰 완화.
"""
import json, os, re, sys
from pathlib import Path

VALID_PREFIXES = ("labor-", "news-", "case-", "guide-", "daily-", "safety-")   # safety- 는 2026-10-27 안전 데스크 신설
BANNED_HEADERS = ("도입부", "본론", "결론", "배경과 맥락", "마무리")
MIN_CONTENT_LEN_DEEPDIVE = 2500
MIN_CONTENT_LEN_BRIEFING = 1500
SEO_DESC_MIN = 140
SEO_DESC_MAX = 155


def strip_html(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html or "")


def check(draft: dict) -> list[str]:
    fails: list[str] = []
    slug = draft.get("slug", "")
    title = draft.get("title", "")
    content = draft.get("content", "") or ""
    seo_desc = draft.get("seo_description", "") or ""
    category = draft.get("category", "")
    is_briefing = slug.startswith("daily-") or category == "뉴스브리핑"

    # 5. slug prefix
    if not any(slug.startswith(p) for p in VALID_PREFIXES):
        fails.append(
            f"[5] slug prefix 누락: '{slug}' — 반드시 {VALID_PREFIXES} 중 하나로 시작해야 함"
        )

    # 1. content text length
    text = strip_html(content).strip()
    min_len = MIN_CONTENT_LEN_BRIEFING if is_briefing else MIN_CONTENT_LEN_DEEPDIVE
    if len(text) < min_len:
        fails.append(f"[1] content 길이 미달: {len(text)}자 < {min_len}자 (HTML 제거 후)")

    # 2. HTML 변환 검증
    if not (re.search(r"<p[\s>]", content) or re.search(r"<h2[\s>]", content)):
        fails.append("[2] HTML 미변환: <p> 또는 <h2> 태그 없음 — 마크다운 그대로 발행 의심")

    # 3. raw markdown 잔존
    md_patterns = []
    if re.search(r"(?m)^#\s", content):
        md_patterns.append("^# header")
    if re.search(r"(?m)^##\s", content):
        md_patterns.append("^## header")
    if re.search(r"(?m)^```", content):
        md_patterns.append("```code fence")
    # **bold** — HTML 안에 있는 경우는 OK, 텍스트 부분만 체크
    if re.search(r"(?<![<])\*\*[^*\n]{1,80}\*\*", strip_html(content)):
        md_patterns.append("**bold**")
    if md_patterns:
        fails.append(f"[3] raw 마크다운 잔존: {', '.join(md_patterns)}")

    # 4. SEO description
    sd_len = len(seo_desc.strip())
    if not is_briefing and not (SEO_DESC_MIN <= sd_len <= SEO_DESC_MAX):
        fails.append(
            f"[4] seo_description {sd_len}자 — {SEO_DESC_MIN}~{SEO_DESC_MAX}자 범위 필요"
        )
    elif is_briefing and sd_len < 100:
        fails.append(f"[4] seo_description {sd_len}자 — 뉴스브리핑도 100자 이상 권장")

    # 6. Q&A 섹션 (뉴스브리핑은 면제)
    if not is_briefing:
        qa_present = bool(re.search(r"<h3[^>]*>\s*Q[1-9.]?\.?", content)) or bool(
            re.search(r"<h2[^>]*>\s*자주\s*묻는", content)
        )
        if not qa_present:
            fails.append("[6] Q&A 섹션 누락: <h3>Q. 또는 <h3>Q1. 형식 필요")

    # 7. faq_data 주석
    if not is_briefing and "faq_data" not in content:
        fails.append("[7] <!-- faq_data [...] --> 주석 누락 (구조화 데이터용)")

    # 8. 금지 헤더 (단독 헤더로)
    banned_found = []
    for kw in BANNED_HEADERS:
        if re.search(rf"<h[23][^>]*>\s*{re.escape(kw)}\s*</h[23]>", content):
            banned_found.append(kw)
    if banned_found:
        fails.append(f"[8] 금지 헤더 사용: {banned_found} — 내용 중심 헤더로 교체 필요")

    # 9. 확정 수치 대조 (known_facts.json) — LLM이 옛 학습지식을 오늘 뉴스로 쓰는 사고 방지
    fails.extend(check_known_facts(title + "\n" + strip_html(content)))

    # 10. 제목에 검색 트렌드/내부 지표 금지 (리드 묻기 방지, 2026-08-16 사고)
    #     제목은 그날 최대 '사건'이어야 하며 검색량은 뉴스가 아니다.
    if re.search(r"검색(량|어|이|은|가)?\s*(몰린|늘어난|급증|폭증|1위|많은|많았)", title) or re.search(
        r"(검색\s*트렌드|조회수|구독자\s*수)", title
    ):
        fails.append(
            "[10] 제목에 검색 트렌드/내부 지표 사용 — 제목은 본문 🔴 1번 '사건'을 써야 함 "
            "(검색량은 뉴스가 아니라 참고 정보)"
        )

    # 11. 기존 발행글과 중복 (2026-08-24 전수조사: 상시 카테고리 324건 중 60건이 중복군)
    fails.extend(check_duplicate(draft))

    # 12. 로컬 검열기 A등급 (2026-10-16 신설)
    fails.extend(check_prose(draft))

    # 13. 브리핑 분류 라벨 (2026-10-27 신설)
    if is_briefing:
        fails.extend(check_taxonomy(content))

    # 14. 꼭지 제목의 해시태그 (2026-11-01 신설)
    if is_briefing:
        fails.extend(check_title_hashtag(content))

    # 15. 섹션 이모지 (2026-11-07 신설)
    if is_briefing:
        fails.extend(check_section_emoji(content))

    # 16. 안전 기사 묶음 (2026-11-10 신설)
    if is_briefing:
        fails.extend(check_safety_roundup(content))

    # 17. 기고·홍보 기사 (2026-11-10 신설)
    if is_briefing:
        fails.extend(check_column_items(content))

    return fails


# ── 룰 11: 중복 발행 차단 ─────────────────────────────────────────────────────
# 왜 게이트에 두는가:
#   에이전트 프롬프트에도 dup-check 가 있었지만 계속 뚫렸다.
#   - 30일 창만 봐서 5주 주기 주제(휴업수당 6회)가 매번 "신선"하게 부활
#   - 같은 날 다른 에이전트가 같은 이슈를 각자 작성 (4/4 원청 사용자성 3건)
#   - 팩트체커는 사실관계만 보고 과거 글과의 중복은 안 봄
#   프롬프트 규칙은 형식이 바뀌면 뚫린다. 발행 직전에 기계적으로 막는다.
#
# 실패 시 정책: Supabase 조회 실패는 통과시킨다(fail-open).
#   네트워크 문제로 파이프라인 전체가 멈추는 게 중복 1건보다 나쁘다. 대신 stderr 경고.

_STOP = set(
    "의 를 을 이 가 에 도 는 은 와 과 로 에서 까지 부터 한 된 하는 있는 없는 수 것 등 및 또는 "
    "그 때 더 안 못 왜 어떻게 무엇 이렇게 완전 정리 가이드 실무 체크리스트 총정리 핵심 기준 "
    "방법 경우 대응 해설 모든 위한 하나 두고 지금 오늘".split()
)


def _keywords(text: str) -> set:
    text = re.sub(r"[🎯📌🔍⚖️]", "", text or "")
    words = re.findall(r"[가-힣A-Za-z0-9]+", text)
    return {w for w in words if len(w) >= 2 and w not in _STOP}



# ── 13. 브리핑 분류 라벨 ────────────────────────────────────────────────
#
# 2026-10-26 에 blog-daily.md 의 분류축을 중요도(🔴🟡🟢)에서 행동축(⚡🔎👀)으로 바꿨다.
# 실측 근거: 31일 252꼭지에서 🟡가 103으로 제일 컸다(= 애매한 것이 다 가는 잡동사니통).
# 기한축도 버렸다 — 앞으로의 기한이 있는 꼭지는 41%뿐이고 57%는 이미 일어난 일이었다.
#
# 🔴 **그런데 다음 날 글이 옛 라벨 그대로 나왔다.** 지침 파일은 크론보다 19시간 먼저
# 고쳐져 있었다. 분류축만이 아니라 「오늘의 한 줄」·소제목·분량까지 **넷 다** 무시됐다.
# 짚이는 이유는 에이전트가 0.2단계에서 전날 브리핑을 읽는다는 것이다 —
# 857줄 지침의 한 줄보다 눈앞의 어제 글이 세다.
#
# 그래서 지침이 아니라 **여기서 막는다.** 기억 `feedback-gate-in-agent-doc-is-skippable`
# 과 같은 결론이다. 라벨은 문자열이라 오판할 여지가 없다.
# 🔴 2026-10-31 — 섹션을 **영역축**으로 바꿨다. 행동축(⚡ 지금 조치할 것 …)은 섹션에서 내리고
#   ⚡ 를 **배지**로 옮겼다. 그래서 종전 「새 축」이 이제 「옛 축」이다.
#   이 목록을 안 고치면 **새 섹션을 옛 축으로 보고 글을 막는다** — 라벨을 코드로 막은 대가다.
#   왜 바꿨나: 행동축은 매일 「이게 ⚡인가」를 필자가 판단해야 해서 흔들렸다(10-30 ⚡ 에
#   「경기 버스 임단협 타결」이 들어왔고 그 업종·지역 밖에는 할 일이 없다). 영역은 판단이 거의 안 든다.
#   그리고 안전 매체를 수집에 넣자 산업안전이 6% → 절반 가까이가 되어 「안전 칸이 빈다」는 반대 근거가 사라졌다.
OLD_LABELS = ["놓치면 안 되는 뉴스", "실무 바로 영향", "알아두면 좋은 것",
              "지금 조치할 것", "기준이 바뀐 것"]
NEW_LABELS = ["근로관계", "노사관계", "산업안전"]


def check_taxonomy(content: str) -> list[str]:
    """브리핑 섹션 라벨이 옛 축이면 막는다. 새 축이 하나라도 있으면 통과시킨다."""
    heads = " ".join(re.findall(r"<h2[^>]*>(.*?)</h2>", content, re.S))
    heads = re.sub(r"<[^>]+>", " ", heads)
    old = [x for x in OLD_LABELS if x in heads]
    new = [x for x in NEW_LABELS if x in heads]
    if new:
        return []                       # 새 축을 쓰고 있다 — 통과
    if not old:
        return []                       # 둘 다 없다. 주간정리 등 다른 꼴이므로 막지 않는다
    return [
        "[13] 브리핑 섹션이 옛 축이다 — " + " · ".join(old) + "\n"
        "      섹션은 **노동법 영역** 셋으로 간다 (2026-10-31 개정)\n"
        "        근로관계  임금·근로시간·연차·해고·퇴직·계약·휴가·모성보호·차별·괴롭힘\n"
        "        노사관계  노조·교섭·단체협약·쟁의·파업·성과급 분쟁·노동위 판정\n"
        "        산업안전  산안법·안전보건·중대재해·산재·사고·감독·위험성평가\n"
        "      행동은 섹션이 아니라 **⚡ 배지**로 붙인다. 기준을 하나라도 만족할 때만:\n"
        "        ·오늘·이번 주 안에 확인·조치해야 한다  ·법 시행·행정기한·사고·판결 등 시간 민감성\n"
        "        ·다수 사업장에 즉시 적용되는 변경이다\n"
        "        특정 업종·지역만이면 ⚡ 가 아니다. 그 한정은 「실무 영향」 문장에서 말한다\n"
        "      꼭지 수 — 전체 6~8, 영역별 0~4, 한 영역이 50%를 넘지 않게. 쓸 꼭지가 없는 영역은 0개로 둔다\n"
        "      ⚡ 가 있는 날은 맨 위에 「⚡ 먼저 볼 것」 인덱스를 둔다(없는 날은 넣지 않는다)\n"
        "      blog-daily.md 2단계를 다시 읽는다."
    ]


def check_title_hashtag(content: str) -> list[str]:
    """꼭지 제목(h3) 끝에 해시태그가 붙으면 막는다.

    2026-11-01 재홍님: 「태그 위치가 너무 쌩뚱 아녀?」
    단정체 제목 끝의 해시태그는 SNS 글처럼 보이고, 대개 제목만으로 이미
    업종이 드러나 중복이다. 범위 한정은 「실무 영향」 문장에서 말한다.
    """
    bad = []
    for raw in re.findall(r"<h3[^>]*>(.*?)</h3>", content, re.S):
        title = re.sub(r"<[^>]+>", " ", raw).strip()
        tags = re.findall(r"#[0-9A-Za-z가-힣·_]+", title)
        if tags:
            bad.append((title, tags))
    if not bad:
        return []
    lines = [
        "[14] 꼭지 제목에 해시태그가 붙었다 — " + str(len(bad)) + "개\n"
        "      제목 끝 해시태그는 쓰지 않는다 (2026-11-01 재홍님 지적).\n"
        "      업종·지역 한정은 「실무 영향」 문장 안에서 문장으로 말한다.\n"
        "        ✗ 삼성바이오 노조, 본교섭 전 파업을 예고했다 #제약바이오\n"
        "        ○ 삼성바이오 노조, 본교섭 전 파업을 예고했다\n"
        "          → 실무 영향 … 제약·바이오 사업장에 한정된 사안이다."
    ]
    for title, tags in bad[:5]:
        lines.append("      · " + title[:60] + "   (" + " ".join(tags) + ")")
    return ["\n".join(lines)]

# ── 룰 15: 브리핑 섹션 이모지 (2026-11-07 신설) ────────────────────────────────
# 2026-11-07 재홍님: 「이모지가 나가는 날이 있고 아닌 날이 있고」.
# 실측 — 11-07 은 영역 셋에 📄🤝🦺 가 다 붙었는데 11-06 은 **셋 다 맨얼굴**이었고
# 11-05 도 마찬가지였다. 사흘이 서로 다른 꼴로 나갔다.
# 규칙 자체는 11-01 에 blog-daily.md 에 들어가 있었다. 지침에만 있어서 뚫린 것이다
# (기억 `feedback-gate-in-agent-doc-is-skippable`). 그래서 여기서 막는다.
SECTION_EMOJI = {
    "근로관계": "📄",
    "노사관계": "🤝",
    "산업안전": "🦺",
    "먼저 볼 것": "⚡",
    "다음 주 달력": "🗓",
    "검색 트렌드": "📊",
    "시행 예정": "⏳",
    "한 줄 브리핑": "📰",
}
# 꼬리 섹션은 종전대로 맨얼굴이다. 여기에 이모지가 붙으면 그것도 막는다.
BARE_SECTIONS = ("오늘의 한 줄", "오늘의 체크포인트", "실무 체크리스트", "자주 묻는 질문")


def check_section_emoji(content: str) -> list[str]:
    missing, extra = [], []
    for raw in re.findall(r"<h2[^>]*>(.*?)</h2>", content, re.S):
        title = re.sub(r"<[^>]+>", " ", raw).strip()
        if not title:
            continue
        bare = title.lstrip("⚡🔎👀📰📊⏳📄🤝🦺🗓📚🔴🟡🟢 ").strip()
        if bare in BARE_SECTIONS:
            if bare != title:
                extra.append(title)
            continue
        want = SECTION_EMOJI.get(bare)
        if want and not title.startswith(want):
            missing.append((title, want))
        # 표에 없는 h2 는 건드리지 않는다 — 새 섹션을 막아서 글을 못 내게 하지 않는다.
    if not missing and not extra:
        return []
    lines = ["[15] 브리핑 섹션 이모지가 어긋났다"]
    if missing:
        lines.append("      영역 섹션에는 이모지를 붙인다 (blog-daily.md 「섹션 제목에 이모지를 붙인다」).")
        for title, want in missing[:6]:
            lines.append("      · " + title[:40] + "   → " + want + " " + title[:40])
    if extra:
        lines.append("      꼬리 섹션에는 이모지를 붙이지 않는다.")
        for title in extra[:6]:
            lines.append("      · " + title[:40])
    lines.append("      ⚡ 는 섹션이 아니라 꼭지(h3) 배지다 — 날마다 개수가 달라도 맞다.")
    return ["\n".join(lines)]


# ── 룰 16: 한 줄 브리핑의 안전 묶음 (2026-11-10 신설) ─────────────────────────
# 재홍님: 「안전쪽 기사는 너무 많다」. 11-10 실측 — 이 칸이 본문의 71%였고
# 안전 39건이 39줄·6,016자를 썼다. 전부 싣는 원칙은 그대로 두고 **묶어서** 싣는다.
# 지침(blog-daily.md)에만 적으면 지켜지는 날과 아닌 날이 갈린다 — 오늘만 두 번 겪었다.
SAFE_KW = ("산재", "안전", "중대재해", "사고", "추락", "화재", "질식", "산안",
           "보건", "작업중지", "위험성평가")
SAFE_LIMIT = 10          # 2026-11-13 복원. 11-10 에 큐레이팅 확인하려고 99 로 일시 해제했던 값.
#   재홍님 「일단 하나씩 바꾸면서 봅시다」. 같은 날 안전 큐레이팅(룰 17)과 2단 묶음(이 룰)이
#   함께 닿으면 안전 블록이 짧아진 이유를 못 가린다 — 걸러서인지 묶어서인지.
#   큐레이팅을 먼저 보내고, 그 결과를 본 뒤 2026-11-13 에 10 으로 되돌린다.
#   되돌릴 때 이 주석도 같이 지운다.


def check_safety_roundup(content: str) -> list[str]:
    i = content.find("한 줄 브리핑")
    if i < 0:
        return []
    seg = content[i:]
    lis = re.findall(r"<li[^>]*>(.*?)</li>", seg, re.S)
    plain = [re.sub(r"<[^>]+>", "", x) for x in lis]
    safe = [t for t in plain if any(w in t for w in SAFE_KW)]
    if len(safe) <= SAFE_LIMIT:
        return []
    if "그 밖의 산업안전" in seg:
        return []
    msg = (
        "[16] 한 줄 브리핑의 안전 기사를 묶지 않았다 — %d건" % len(safe),
        "      안전이 %d건을 넘으면 두 단으로 나눈다. 버리는 게 아니라 묶는 것이다." % SAFE_LIMIT,
        "        1단 <h3>🦺 산업안전 — 오늘 실무에 닿는 것</h3> + <li> 최대 3건",
        "           (제목에 시행·개정·판결·과태료·처벌·의무·기준·고시·공포·지침·단속·감독)",
        "        2단 <p><strong>그 밖의 산업안전 N건</strong> — 제목에 링크를 걸어 쉼표로 잇는다</p>",
        "           매체명과 「원문」 글자는 뗀다. 링크는 하나도 빼지 않는다.",
        "      blog-daily.md 의 「안전 기사는 두 단으로 나눈다」를 다시 읽는다.",
    )
    return ["\n".join(msg)]


# ── 룰 17: 기고·홍보 기사 (2026-11-10 신설) ─────────────────────────────────
# 재홍님: 「퀄이 엉망인 것까지 다 들어오는?」. 11-10 실측 — 안전신문 12건 중 8건이
# [기고]·[칼럼]이었고 그중 다섯이 같은 필자였다. 기고 코너를 통째로 긁어온 것이다.
# 기고는 그 매체의 의견이지 사실의 전달이 아니다. 우리 브리핑이 남의 칼럼 목차가 되면 안 된다.
COLUMN_PAT = re.compile(r"\[\s*(기고|칼럼|특별기고|전문가칼럼|독자기고|산재\s*TV)")
PROMO_KW = ("박람회", "시상", "수상", "캠페인", "워크숍", "세미나", "포럼 열", "인증 획득")


def check_column_items(content: str) -> list[str]:
    i = content.find("한 줄 브리핑")
    if i < 0:
        return []
    seg = content[i:]
    plain = [re.sub(r"<[^>]+>", "", x) for x in re.findall(r"<li[^>]*>(.*?)</li>", seg, re.S)]
    col = [t for t in plain if COLUMN_PAT.search(t)]
    promo = [t for t in plain if any(w in t for w in PROMO_KW)]
    if not col and not promo:
        return []
    lines = ["[17] 브리핑에 기고·홍보 기사가 들어갔다 — 기고 %d건 · 홍보 %d건" % (len(col), len(promo)),
             "      싣는 것은 제도·기준 변경 · 판결·처벌·감독 · 통계·실태다.",
             "      기고는 그 매체의 의견이고, 인증·수상·박람회는 홍보다. 둘 다 뺀다.",
             "      blog-daily.md 의 「안전 기사는 먼저 고른다」를 다시 읽는다."]
    for t in (col + promo)[:5]:
        lines.append("      · " + t.strip()[:66])
    return ["\n".join(lines)]


def check_duplicate(draft: dict) -> list[str]:
    slug = draft.get("slug", "")
    category = draft.get("category", "")
    # 뉴스브리핑은 매일 그날 뉴스를 다루므로 제외. 뉴스해설도 사건 전개에 따른 재방문이 정당.
    if slug.startswith("daily-") or category in ("뉴스브리핑", "뉴스해설"):
        return []

    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and key):
        print("  [11] skip — SUPABASE 환경변수 없음 (중복검사 미수행)", file=sys.stderr)
        return []

    import urllib.parse
    import urllib.request

    try:
        q = urllib.parse.urlencode(
            {
                "select": "slug,title,subtitle,published_at",
                "category": "neq.뉴스브리핑",
                "order": "published_at.desc",
                "limit": "1000",
            }
        )
        req = urllib.request.Request(
            f"{url}/rest/v1/blog_articles?{q}",
            headers={"apikey": key, "Authorization": f"Bearer {key}"},
        )
        rows = json.loads(urllib.request.urlopen(req, timeout=20).read())
    except Exception as e:  # fail-open
        print(f"  [11] skip — 조회 실패({type(e).__name__}), 중복검사 미수행", file=sys.stderr)
        return []

    mine = _keywords(draft.get("title", "")) | _keywords(draft.get("subtitle", ""))
    if not mine:
        return []

    # 단순 토큰 겹침(자카드)으로는 못 잡는다.
    #  예) "회사가 문을 닫는다면 — 경영악화·천재지변 휴업수당 계산법" (8/24)
    #      "경영이 어려워 휴업을 선언한다 — 근기법 제46조 요건과 휴업수당 지급 의무" (7/19)
    #      → 같은 글인데 표현이 달라 공통 5개·자카드 0.13. 임계값을 낮추면 오탐이 폭증한다.
    #  겹친 5개가 하필 휴업수당·제46조·귀책사유 — 이 분야에서 드물게 쓰이는 '식별어'다.
    #  그래서 코퍼스 전체에서 희소한 단어(=주제를 특정하는 단어)만 세고, 흔한 단어는 버린다.
    df = {}
    for r in rows:
        for w in _keywords(r.get("title", "")) | _keywords(r.get("subtitle") or ""):
            df[w] = df.get(w, 0) + 1
    total = max(len(rows), 1)
    RARE_MAX = max(3, int(total * 0.05))  # 전체의 5% 이하에만 등장 = 식별어

    hits = []
    for r in rows:
        if r.get("slug") == slug:  # 재발행/수정 케이스는 자기 자신 제외
            continue
        theirs = _keywords(r.get("title", "")) | _keywords(r.get("subtitle") or "")
        if not theirs:
            continue
        overlap = mine & theirs
        rare = {w for w in overlap if df.get(w, 0) <= RARE_MAX}
        # 법조항(제46조 등)은 주제를 강하게 특정하므로 별도 가산
        arts = {w for w in rare if re.fullmatch(r"제\d+조(의\d+)?", w)}
        score = len(rare) + len(arts)
        if len(rare) >= 3 and score >= 4:
            hits.append((score, len(rare), r, rare))

    if not hits:
        return []

    hits.sort(reverse=True, key=lambda x: (x[0], x[1]))

    # 임계 보정 (실측 기준):
    #   실제 반복 4건(휴업수당·임원·법인격·취업규칙)은 식별어 5~9개.
    #   경계 사례(퇴직연금 DB/DC, 통상임금 재직조건)는 4개 — 각도가 달라 통과시켜야 한다.
    #   4개까지 차단하면 애매한 날 글이 아예 안 나간다(2026-08-24 전면중단 재현). 경고만 남긴다.
    if hits[0][1] < 5:
        s, n, top, ov = hits[0]
        print(
            f"  [11] 경고(차단 아님) — '{top.get('title','')[:40]}'"
            f"({top.get('published_at','')[:10]})와 식별어 {n}개 겹침: {' '.join(sorted(ov))[:50]}",
            file=sys.stderr,
        )
        return []

    score, nrare, top, ov = hits[0]
    detail = "; ".join(f"{h[2].get('published_at','')[:10]} {h[2].get('slug')}" for h in hits[:3])
    return [
        f"[11] 기존 글과 중복 의심 {len(hits)}건 — 최고 유사 '{top.get('title','')[:44]}' "
        f"({top.get('published_at','')[:10]}, 식별어 {nrare}개) "
        f"| 겹침: {' '.join(sorted(ov))[:70]} | 대상: {detail} "
        f"→ 같은 질문의 반복이면 주제 변경, 새 판례·법개정 등 새 사건이 있으면 그 근거를 제목·리드에 명시할 것"
    ]


def _load_facts() -> dict:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known_facts.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _pub_year(_text: str = "") -> int:
    """발행 기준 연도 (KST). 사고 재현 테스트를 위해 GATE_PUB_YEAR 로 덮어쓸 수 있다."""
    override = os.environ.get("GATE_PUB_YEAR")
    if override and override.isdigit():
        return int(override)
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(hours=9)).year


# ── 룰 12: 로컬 검열기 ────────────────────────────────────────────────────────
# 왜 여기에 두는가 (2026-10-16):
#   검열기(문체·문장부호·띄어쓰기·AI수사)는 2026-10-12 에 blog-review 에이전트 **문서 안**
#   파이썬 블록으로 걸어 뒀다. 그런데 나흘 동안 `logs/blog-agents/review-gate.log` 가
#   만들어지지 않았다 — 에이전트가 그 코드를 한 번도 실행하지 않았다.
#   **에이전트 문서에 적힌 코드도 결국 지시이고, 지시는 건너뛸 수 있다.**
#   그래서 이미 「우회 금지·BLOCKING」으로 박혀 있고 필자 다섯이 전부 돌리는
#   이 게이트 안으로 옮긴다. 검사를 거치지 않고 발행되는 경로가 없어진다.
#
# A등급만 막는다. B등급은 문맥 판단이 필요해 막으면 오탐으로 발행이 멈춘다.
# 검열기 자체가 없거나 터지면 통과시킨다(fail-open) — 문장 다듬기 때문에
# 사실이 맞는 글을 못 내보내는 쪽이 더 비싸다.

BLOG_GATE = Path.home() / ".claude" / "scripts" / "blog_gate.py"


# 🔴 2026-12-10 (#396) — 차단 사유가 사람에게 **모순된 채** 전달되던 것을 고쳤다.
#
#   종전: A등급 줄만 뽑고 머리말에 「검열기 A등급」이라고 못박았다.
#   그런데 검열기(outbound_gate.py)는 **여러 검사에서 독립적으로** 차단한다 —
#   문장부호·띄어쓰기 A · 내용금지 · 의미범주 · AI수사 · 쉼표.
#   그래서 **A등급이 0건인데 의미범주로 막힌 경우** 뽑을 줄이 없어 본문 끝 400자가 나오고,
#   머리말은 여전히 「A등급」이었다. 2026-12-09 은평 글이 그렇게 멈췄다 —
#   실제로 걸린 것은 「[의미범주] [R1 관형어+구체명사] 65행 「모든 노선」」 한 곳이었고
#   A등급 집계는 전부 0이었다. 사람은 A등급을 찾다가 못 찾는다.
#
#   🔴 **차단 판정은 손대지 않는다.** 고치는 것은 알림뿐이다 —
#      ① 실제로 걸린 **검사명** ② **줄번호** ③ 뽑기 실패 시 **그 사실을 적고 차단은 유지**.
#
#   검열기 출력 형식(outbound_gate.py) — 들여쓰기로 가른다.
#      "  [라벨] 머리말"      ← 공백 2칸. 검사 하나
#      "     세부 줄"         ← 공백 5칸. 그 검사의 걸린 항목
_LABEL = re.compile(r"^ {1,3}\[([^\]]{1,20})\] ?(.*)$")
_CLEAN = ("A등급(반드시 교정) 0건", "통과", "걸린 항목 없음", "검사 안 함", "(출력 없음)")
_ROW = re.compile(r"^\s*(\[A\]|\[B\]|\[R\d|\[스코프\]|\[빈도\]|\[밀도\]|\(전체)")


def _prose_message(out: str, code: int) -> str:
    """검열기 출력에서 **실제로 걸린 검사명과 줄번호**를 뽑아 사람이 읽을 사유를 만든다.

    뽑기에 실패해도 **빈 사유로 끝내지 않는다** — 그러면 「왜 막혔는지 모르는 차단」이 된다.
    그 경우 사유 추출 실패임을 적고 원문 꼬리를 붙인다. 차단은 그대로 유지된다.
    """
    sections: "list[tuple[str, str, list[str]]]" = []
    cur = None
    for raw in out.splitlines():
        m = _LABEL.match(raw)
        if m:
            cur = (m.group(1), m.group(2).strip(), [])
            sections.append(cur)
            continue
        if cur is not None and raw.startswith("    ") and raw.strip():
            cur[2].append(raw.strip())

    # 걸린 검사 = 머리말이 「0건·통과」가 아니거나, 경고가 아닌 세부 줄이 있는 것
    hits = []
    for label, head, rows in sections:
        hard = [r for r in rows if not r.startswith("(경고)") and _ROW.match(r)]
        dirty = head and not any(c in head for c in _CLEAN)
        if hard or dirty:
            hits.append((label, head, hard or rows))

    # 🔴 검열기는 라벨 없이 ★ 로 「검사 자체를 못 했다」를 알린다 —
    #   본문 추출 실패·파일 없음·엔진 없음. 2026-12-10 실측: research-* draft 를 넘기면
    #   「★ 검사할 본문이 없음(한글 0자)」로 exit 1 이 난다.
    #   이걸 못 집으면 「사유 미상」으로 끝나고, **종전 코드는 「A등급을 고쳐라」라고 했다.**
    #   실제 원인은 추출 실패인데 사람은 A등급을 찾는다. 그래서 이름을 붙여 준다.
    if not hits:
        stars = [l.strip().lstrip("★ ").strip() for l in out.splitlines() if l.strip().startswith("★")]
        if stars:
            return (f"[12] 검열기 차단(exit {code}) — 걸린 검사: 검열기가 검사를 못 했다\n"
                    "      🔴 글의 문제가 아니라 **검사 자체가 안 된 것**이다. 아래를 먼저 본다\n      "
                    + "\n      ".join(f"└ {t}" for t in stars[:6]))
        tail = out.strip()[-400:] or "(검열기가 아무것도 출력하지 않았다)"
        return (f"[12] 검열기 차단(exit {code}) — 🔴 **사유를 뽑지 못했다. 차단은 유지한다**\n"
                "      검열기 출력에서 걸린 검사를 찾지 못했다. 출력 형식이 바뀌었을 수 있다.\n"
                "      아래 원문을 보고 판단한다 (끝 400자):\n      " + tail.replace("\n", "\n      "))

    names = " · ".join(h[0] for h in hits)
    lines = []
    for label, head, rows in hits:
        if head:
            lines.append(f"[{label}] {head}")
        for r in rows[:6]:
            lines.append(f"  └ [{label}] {r}")
    # 줄번호가 있으면 머리말에 모아 준다 — 사람이 바로 그 줄로 간다
    nums = []
    for l in lines:
        for n in re.findall(r"(\d+)\s*행", l):
            if n not in nums:
                nums.append(n)
    where = f" · {', '.join(nums[:8])}행" if nums else ""
    body = "\n      ".join(lines[:14])
    return (f"[12] 검열기 차단(exit {code}) — 걸린 검사: {names}{where}\n"
            f"      아래를 고친 뒤 다시 돌린다\n      {body}")


def check_prose(draft: dict) -> list[str]:
    if not BLOG_GATE.exists():
        print(f"  [12] skip — 검열기 없음({BLOG_GATE})", file=sys.stderr)
        return []
    import subprocess
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(draft, f, ensure_ascii=False)
        tmp = f.name
    try:
        r = subprocess.run(
            [sys.executable, str(BLOG_GATE), tmp],
            capture_output=True, text=True, timeout=180,
        )
    except Exception as e:  # fail-open
        print(f"  [12] skip — 검열기 실행 실패({type(e).__name__})", file=sys.stderr)
        return []
    finally:
        os.unlink(tmp)

    out = (r.stdout or "") + (r.returncode and (r.stderr or "") or "")
    if r.returncode == 0:
        return []
    if r.returncode != 1:  # 2 = 사용법 등
        print(f"  [12] skip — 검열기 exit={r.returncode}", file=sys.stderr)
        return []

    # 걸린 줄만 뽑아 보여 준다. 고칠 수 있게 「무엇을 → 무엇으로」가 같이 나와야 한다.
    return [_prose_message(out, r.returncode)]


def check_known_facts(text: str) -> list[str]:
    """본문에 등장하는 '{연도}년 ... 최저임금 {금액}' / '국민연금 ... {요율}%' 를
    known_facts.json의 확정값과 기계적으로 대조한다."""
    facts = _load_facts()
    fails: list[str] = []

    def norm(num: str) -> int:
        return int(num.replace(",", "").replace(" ", ""))

    # --- 최저임금: "2027년 ... 최저임금 ... 10,700원" (연도와 금액이 60자 이내에 함께 등장)
    mw = {k: v for k, v in facts.get("minimum_wage", {}).items() if k.isdigit()}
    if mw:
        for m in re.finditer(r"(20\d{2})\s*년[^.。\n]{0,60}?최저임금[^.。\n]{0,60}?([\d,]{4,7})\s*원", text):
            year, amount = m.group(1), norm(m.group(2))
            if year in mw and amount != mw[year]:
                fails.append(
                    f"[9] 최저임금 불일치: 본문 '{year}년 … {m.group(2)}원' vs 확정값 {mw[year]:,}원 "
                    f"— known_facts.json 확인 후 수정 (옛 연도 수치를 오늘 뉴스로 쓴 것 아닌지 점검)"
                )
        # 역방향: 금액이 먼저, 연도가 뒤 ("최저임금 10,320원 ... 2026년")
        for m in re.finditer(r"최저임금[^.。\n]{0,30}?([\d,]{4,7})\s*원[^.。\n]{0,40}?(20\d{2})\s*년", text):
            amount, year = norm(m.group(1)), m.group(2)
            if year in mw and amount != mw[year]:
                fails.append(
                    f"[9] 최저임금 불일치: 본문 '{m.group(1)}원 … {year}년' vs 확정값 {mw[year]:,}원"
                )

    # --- 최저임금 '확정고시 연도' 검사
    # 최저임금 고시는 항상 '다음 연도분'을 그 전해 8월에 한다.
    # 따라서 "{연도}년 (적용) 최저임금을 … 확정고시" 에서 연도가 발행연도 이하이면
    # 옛 뉴스를 오늘 뉴스로 쓴 것 (2026-08 사고 유형).
    pub_year = _pub_year(text)
    for m in re.finditer(
        r"(20\d{2})\s*년(?:도)?\s*(?:적용\s*)?최저임금[^.。\n]{0,80}?(확정고시|확정 고시|고시했다|고시된다|의결했다)",
        text,
    ):
        year = int(m.group(1))
        if year <= pub_year:
            fails.append(
                f"[9] 최저임금 고시연도 오류: '{year}년 최저임금 … {m.group(2)}' — "
                f"최저임금 고시는 다음 연도분을 전년 8월에 한다. {pub_year}년에 고시되는 건 "
                f"{pub_year + 1}년 적용분({mw.get(str(pub_year + 1), '?')}원)이다. "
                f"작년 뉴스를 오늘 뉴스로 쓴 것 아닌지 확인"
            )

    # --- 국민연금 보험료율: "2026년 ... 9.5%"
    np_rate = {k: v for k, v in facts.get("national_pension_rate", {}).items() if k.isdigit()}
    if np_rate:
        for m in re.finditer(r"국민연금[^.。\n]{0,40}?(20\d{2})\s*년[^.。\n]{0,40}?(\d{1,2}(?:\.\d)?)\s*%", text):
            year, rate = m.group(1), float(m.group(2))
            if year in np_rate and abs(rate - np_rate[year]) > 0.01:
                fails.append(
                    f"[9] 국민연금 보험료율 불일치: 본문 '{year}년 … {rate}%' vs 확정값 {np_rate[year]}%"
                )

    # --- 안전보건공시제 건설공사 기준액
    sd = facts.get("safety_disclosure", {})
    if sd.get("대상_건설공사금액_억원"):
        if re.search(r"안전보건|공시제", text) and re.search(r"1조\s*2\s*천억|1조2000억|1조 2,000억", text):
            fails.append(
                f"[9] 안전보건공시제 건설공사 기준 오류 의심: '1조 2천억' 표현 발견 "
                f"— 확정 기준은 {sd['대상_건설공사금액_억원']:,}억 원"
            )

    return fails


def main():
    if len(sys.argv) < 2:
        print("Usage: pre_publish_gate.py <draft.json|->", file=sys.stderr)
        sys.exit(2)

    arg = sys.argv[1]
    if arg == "-":
        draft = json.load(sys.stdin)
    else:
        draft = json.loads(Path(arg).read_text(encoding="utf-8"))

    fails = check(draft)
    slug = draft.get("slug", "(no slug)")
    if fails:
        print(f"❌ FAIL [{slug}] — {len(fails)}개 차단 룰 위반:", file=sys.stderr)
        for f in fails:
            print(f"  - {f}", file=sys.stderr)
        sys.exit(1)
    print(f"✅ PASS [{slug}] — 차단 룰 모두 통과")
    sys.exit(0)


if __name__ == "__main__":
    main()
