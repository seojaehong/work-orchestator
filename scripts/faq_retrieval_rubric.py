#!/usr/bin/env python3
"""FAQ 검색 루브릭 — Jev 재선택이 실제로 얼마나 고치는지 잰다 (2026-10-04 신설).

왜 /api/chat 을 부르지 않나.
  ① 재홍님이 「의미 없는 테스트 호출은 하지 말라」고 했다. 생성까지 부르면 비용이 붙는데
     **이번에 바꾼 것은 생성이 아니라 검색(①②)** 이다. 생성을 섞으면 무엇이 좋아졌는지 못 가린다.
  ② 그래서 앱이 하는 일을 그대로 재현한다 — 임베딩 → search_faq_combined(16) → 재선택(5).

채점 방식 (2026-10-05 전면 개정 — 그 전 숫자와 비교하지 말 것)

  **후보를 하나씩 따로 판정한다.** 5개를 묶어서 물으면 서로 영향을 준다.
  실측: 같은 질의가 묶음에서 5점, 독립으로 물으면 0점인 것이 24질의 중 6건이었다.
  묶음 판정은 ±5점씩 흔들려서 **고친 효과보다 자의 오차가 컸다** — 그 자로는
  무엇이 좋아졌는지 말할 수 없다. 그래서 자부터 고쳤다.

  **판정을 캐시한다**(results/faq-gold-cache.json). (질의, 후보문장)이 같으면 같은 판정.
  수정 전후를 같은 자로 재기 위한 것이다. 캐시를 지우면 자가 다시 흔들린다.

  **천장을 같이 낸다.** 후보 16건 중 맞는 것이 몇 개인가. 5보다 작으면 그 질의는
  검색을 완벽히 고쳐도 5/5 가 안 된다 — **검색 문제가 아니라 내용이 없는 것**이다.
  목표 점수를 말하기 전에 이 값을 먼저 본다.

  **answerable@5** — top5 에 맞는 것이 하나라도 있나. 가장 덜 흔들리는 지표다.

  O/X 는 **한 글자 응답만** 받는다. 전에는 답변 아무 데서나 O/X 를 긁어
  설명문 속 글자가 점수가 됐다(`t.replace("O","O")` 라는 아무 일도 안 하는 줄도 있었다).

  판정 기준에 「말투가 같아도 주제가 다르면 틀림」을 명시한다 —
  2026-10-04 에 「부당노동행위 구제신청 기한」 질의 1위가 「실업급여 신청 기한」이었다.
  2026-10-05 에는 「월급을 안 줘요」 상위 5건이 전부 「월급을 상품권으로 줘도 되나」였다.

⚠ 운영 Jev 는 Vertex(gemini-2.5-flash)를 쓴다. 이 하네스는 자격증명이 서버에 없어
  gpt-4o-mini 로 돌린다. **기법의 효과를 재는 것이고 운영 모델 성능이 아니다.**

    python3 faq_retrieval_rubric.py            # 전체
    python3 faq_retrieval_rubric.py --n 6      # 앞 6질의만
"""
import hashlib, json, os, re, sys, urllib.request

U = os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
K = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SERVICE_KEY")
OAI = os.environ.get("OPENAI_API_KEY")
SH = {"apikey": K, "Authorization": f"Bearer {K}", "Content-Type": "application/json"}
OH = {"Authorization": f"Bearer {OAI}", "Content-Type": "application/json"}

# 두 종류의 사용자를 섞는다 — 당사자(구어체)와 실무자(법률어·조문·번호).
# 2026-10-04 실측: 챗봇에 실제로 들어온 질문은 당사자 어투가 다수였고,
# 뉴스레터 구독자는 회사·노무법인 도메인이 절반이었다. 둘 다 와야 한다.
QUERIES = [
    "월급을 안 줘요",
    "사장이 갑자기 나가라고 했어요",
    "부당노동행위 구제신청은 언제까지 해야 하나요?",
    "연차는 입사하고 언제부터 생기나요?",
    "수습 기간에 해고당했는데 부당해고인가요?",
    "직장에서 괴롭힘을 당하고 있어요 어디에 신고하나요?",
    "퇴직금은 어떻게 계산하나요?",
    "근로기준법 제33조 이행강제금은 얼마인가요?",
    "통상임금에 상여금이 포함되나요?",
    "단체협약의 유효기간은 최대 몇 년인가요?",
    "주 52시간을 넘겨 일하면 어떻게 되나요?",
    "실업급여를 받으려면 얼마나 일해야 하나요?",
    "임금피크제가 무효가 된 판례가 있나요?",
    "원청이 사용자로 인정되는 기준이 뭔가요?",
    "취업규칙을 불리하게 바꿀 때 동의가 필요한가요?",
    "산재 신청은 어떻게 하나요?",
    "육아휴직은 몇 번 나눠 쓸 수 있나요?",
    "5인 미만 사업장도 근로기준법이 적용되나요?",
    "쟁의행위 중 직장폐쇄를 할 수 있나요?",
    "근로자파견과 도급은 어떻게 구분하나요?",
    "교섭단위 분리는 어떤 경우에 인정되나요?",
    "최저임금에 식대가 포함되나요?",
    "경영상 해고의 요건은 무엇인가요?",
    "노동위원회 구제신청과 민사소송을 같이 할 수 있나요?",
]


def post(url, body, headers, timeout=90):
    return json.load(urllib.request.urlopen(
        urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST"),
        timeout=timeout))


def embed(q):
    d = post("https://api.openai.com/v1/embeddings",
             {"model": "text-embedding-3-small", "input": q}, OH, 60)
    return d["data"][0]["embedding"]


STOP = {"되나요", "어떻게", "하나요", "있나요", "경우"}
SUFFIX = ["인가요", "하나요", "되나요", "있나요", "나요", "까요", "해야", "해요",
          "에서", "에게", "으로", "은", "는", "이", "가", "을", "를", "에", "의", "도", "만", "과", "와", "로"]


def lex_query(raw):
    """운영 lex-query.ts 와 같은 규칙. 어순을 바꾸지 않는다."""
    out = []
    for t in re.split(r"[\s,.!?~·／/()\[\]{}\"'“”‘’:;]+", raw or ""):
        if len(t) < 2:
            continue
        w = t
        for sfx in SUFFIX:
            if len(w) > len(sfx) and w.endswith(sfx):
                cut = w[: -len(sfx)]
                if len(cut) >= 2:
                    w = cut
                break
        if len(w) < 2 or w in STOP:
            continue
        out.append(w)
        if len(out) >= 5:
            break
    return " ".join(out) if out else raw


def retrieve(q, k=100, jev_in=16):
    """운영 faq.ts 와 같은 경로 — 내용어 질의 + K=100 → final_rank 순 상위 16.

    semantic_sim 재정렬은 넣었다가 뺐다. RPC 가 두 분기를 FULL OUTER JOIN 하고
    COALESCE(similarity, 0) 를 쓰므로 **0 은 「의미 분기에 없다」는 뜻**이다.
    그걸로 정렬하면 어휘로만 걸린 정답이 전부 맨 뒤로 간다(산재 38건 → top5 0건).
    """
    rows = post(f"{U}/rest/v1/rpc/search_faq_combined",
                {"query_text": lex_query(q), "query_embedding": embed(q),
                 "max_results": k, "canonical_only": False}, SH)
    return [(r.get("question") or "")[:140] for r in rows[:jev_in]]


def chat(prompt, max_tokens=300):
    d = post("https://api.openai.com/v1/chat/completions",
             {"model": "gpt-4o-mini", "temperature": 0.2, "max_tokens": max_tokens,
              "messages": [{"role": "user", "content": prompt}]}, OH, 90)
    return d["choices"][0]["message"]["content"]


def jev(q, cands, n=5):
    """순서를 뒤집어 두 번 묻고 교차만 앞세운다 — jev.ts 와 같은 방식."""
    def ask(order):
        lst = "\n".join(f"{i+1}. {cands[idx]}" for i, idx in enumerate(order))
        t = chat(f"질문에 **실제로 답이 되는** 후보를 고르세요.\n\n질문: {q}\n\n후보:\n{lst}\n\n"
                 "규칙\n- 말투나 문장 꼴이 비슷한 것이 아니라 **주제가 같은 것**을 고릅니다.\n"
                 f"- 답이 되는 것이 {n}개보다 적으면 적게 고릅니다. 숫자를 채우지 마세요.\n"
                 "- 설명 없이 **번호만 쉼표로** 적습니다. 좋은 순서대로.", 120)
        out = []
        for m in [int(x) for x in re.findall(r"\d+", t)]:
            if 1 <= m <= len(order) and order[m-1] not in out:
                out.append(order[m-1])
        return out[:n]
    fwd = list(range(len(cands)))
    a, b = ask(fwd), ask(fwd[::-1])
    score = lambda i: (i in a) + (i in b)
    rank = lambda i: sum(x for x in (a.index(i) if i in a else None,
                                     b.index(i) if i in b else None) if x is not None) \
                      / max(1, score(i)) if score(i) else 99
    picked = sorted([i for i in fwd if score(i)], key=lambda i: (-score(i), rank(i)))
    rest = [i for i in fwd if not score(i)]
    return [cands[i] for i in (picked + rest)[:n]]   # 정확히 n 개 — 비교를 공정하게


GOLD = "/home/ubuntu/work-orchestrator/results/faq-gold-cache.json"


def _gold_load():
    try:
        return json.load(open(GOLD, encoding="utf-8"))
    except Exception:
        return {}


def _gold_save(g):
    os.makedirs(os.path.dirname(GOLD), exist_ok=True)
    json.dump(g, open(GOLD, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def judge_one(q, cand, gold):
    """후보 **한 건만** 보고 O/X 를 받는다. 판정은 캐시한다.

    🔴 2026-10-05 에 「한 번에 5개」에서 바꿨다. 묶어서 물으면 서로 영향을 준다 —
    같은 질의가 묶음에서 5점, 따로 물으면 0점이 나오는 일이 24질의 중 6건이었다.
    묶음 판정은 **고친 효과보다 잡음이 커서** 무엇이 좋아졌는지 가릴 수 없었다.

    캐시가 핵심이다. (질의, 후보문장) 이 같으면 같은 판정을 쓴다 —
    그래야 수정 전후를 **같은 자로** 잴 수 있다. 캐시를 지우면 자가 다시 흔들린다.
    """
    key = hashlib.sha1((q + "||" + cand).encode()).hexdigest()
    if key in gold:
        return gold[key] == "O"
    verdict = None
    for attempt in range(2):
        t = chat(f"질문: {q}\n\n후보: {cand}\n\n"
                 "이 후보가 **그 질문의 주제에 답이 되는지** 판정하세요.\n"
                 "기준 — 말투나 문장 꼴이 비슷해도 **주제가 다르면 X** 입니다.\n"
                 "(예: 「언제까지 해야 하나요」가 같아도 실업급여와 부당노동행위는 다른 주제)\n"
                 "O 또는 X 한 글자만 답하세요. 설명 금지.", 5)
        m = re.fullmatch(r"\s*([OXＯＸox])\s*\.?\s*", t)
        # 느슨하게 받지 않는다. 한 글자가 아니면 다시 묻고, 그래도 아니면 X 로 본다.
        # 예전에는 답변 아무 데서나 O/X 를 긁어서 설명문 속 글자까지 점수가 됐다.
        if m:
            verdict = m.group(1).upper().replace("Ｏ", "O").replace("Ｘ", "X")
            break
    if verdict is None:
        verdict = "X"
    gold[key] = verdict
    return verdict == "O"


def score(q, items, gold):
    return sum(1 for t in items if judge_one(q, t, gold))


def main():
    if not (U and K and OAI):
        sys.exit("SUPABASE_URL / SERVICE_KEY / OPENAI_API_KEY 필요")
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else len(QUERIES)
    reps = int(sys.argv[sys.argv.index("--reps") + 1]) if "--reps" in sys.argv else 3
    gold = _gold_load()
    before_n = len(gold)
    rows, base_tot, ceil_tot = [], 0, 0
    runs = [[] for _ in range(reps)]       # 반복별 Jev 점수 합
    ans_runs = [0] * reps                  # 반복별 answerable@5

    for q in QUERIES[:n]:
        c = retrieve(q)
        if len(c) < 2:
            print(f"  ⚠ 후보 부족, 건너뜀: {q}"); continue

        # 천장 — 후보 묶음(16건) 안에 **맞는 것이 몇 개나 있나**.
        # 이게 5보다 작으면 그 질의는 아무리 잘 골라도 5/5 가 안 된다. 검색이 아니라 내용 문제다.
        ceiling = min(5, score(q, c, gold))
        base = score(q, c[:5], gold)        # 재선택 없이 상위 5
        base_tot += base; ceil_tot += ceiling

        jv, ja = [], []
        for r in range(reps):
            picked = jev(q, c, 5)
            sc = score(q, picked, gold)
            jv.append(sc); runs[r].append(sc)
            hit = 1 if sc > 0 else 0
            ja.append(hit); ans_runs[r] += hit

        rows.append((q, base, ceiling, jv))
        spread = f"{min(jv)}~{max(jv)}" if min(jv) != max(jv) else f"{jv[0]}"
        flag = "  ⚠천장" if ceiling < 5 else ""
        print(f"  검색 {base}/5 → Jev {spread}/5  (천장 {ceiling}/5){flag}  {q[:38]}")

    _gold_save(gold)
    tot = len(rows) * 5
    means = [sum(r) for r in runs]
    print(f"\n{'='*62}")
    print(f"질의 {len(rows)}개 · 반복 {reps}회 · 판정 캐시 {before_n} → {len(gold)}건")
    print(f"  검색만          {base_tot}/{tot} = {base_tot/max(1,tot)*100:.1f}%   (결정적)")
    print(f"  Jev 재선택 후   평균 {sum(means)/reps:.1f}/{tot} = {sum(means)/reps/max(1,tot)*100:.1f}%"
          f"   (회차별 {', '.join(str(m) for m in means)})")
    print(f"  천장            {ceil_tot}/{tot} = {ceil_tot/max(1,tot)*100:.1f}%   ← 내용이 없는 만큼 못 올라간다")
    am = sum(ans_runs) / reps
    print(f"  answerable@5    평균 {am:.1f}/{len(rows)} = {am/max(1,len(rows))*100:.1f}%"
          f"   (회차별 {', '.join(str(a) for a in ans_runs)})")
    print(f"{'='*62}")

    gaps = [r for r in rows if r[2] < 5]
    if gaps:
        print("\n내용이 모자란 질의 (검색을 고쳐도 못 올라간다):")
        for q, b, ce, jv in sorted(gaps, key=lambda r: r[2]):
            print(f"  천장 {ce}/5  {q}")
    low = sorted([r for r in rows if r[2] >= 5], key=lambda r: sum(r[3]))[:4]
    if low:
        print("\n내용은 있는데 못 꺼내는 질의 (검색을 고치면 오른다):")
        for q, b, ce, jv in low:
            print(f"  Jev {min(jv)}~{max(jv)}/5 (천장 {ce})  {q}")

    json.dump([{"query": q, "base": b, "ceiling": ce, "jev_runs": jv} for q, b, ce, jv in rows],
              open("/home/ubuntu/work-orchestrator/results/faq-retrieval-rubric.json", "w",
                   encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
