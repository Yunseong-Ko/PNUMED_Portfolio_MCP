# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.2", "playwright>=1.40"]
# ///
"""부산대학교 의대학사(imedsis) 학생용 MCP 서버. 조회 전용.

로그인은 이 서버가 띄운 크롬 창에서 사용자가 직접 한다. 비밀번호는 다루지 않는다.
요청 본문은 사이트 스크립트가 암호화하므로 직접 호출하지 않고,
화면을 열어 평문 JSON으로 오는 응답만 읽는다.
"""
import asyncio
import sys
from pathlib import Path

BASE = "https://imedsis.pusan.ac.kr/main.do"
PROFILE = Path.home() / ".pnumed-portfolio-mcp" / "profile"
REPORT_FORMS = [
    "초진기록지(외래, 예진, 입원)",
    "경과기록지(SOAP)",
    "수술참여기록지",
    "환자안전 사례 성찰보고서",
    "의료윤리 사례 성찰보고서",
]
# 왼쪽 메뉴 링크의 id가 곧 화면 번호다(#_번호). 화면 안 요소 id에는 tabPgm번호가 붙는다.
REPORT_PGM = "000000000000263"  # 임상실습 활동성과 보고서
PLAN_PGM = "000000000000256"  # 학업계획 및 성찰보고서

_ctx = None
_lock = asyncio.Lock()


def clean(v):
    """사이트는 빈 값을 문자열 "null"로 준다."""
    return None if v in ("null", "", None) else v


def normalize_reports(rows):
    return [
        {
            "no": clean(r.get("REPORT_NO")),
            "form": clean(r.get("FORM_ITEM_NM")),
            "year": clean(r.get("SYEAR")),
            "term": clean(r.get("TERM_GCD_NM")),
            "final_eval": clean(r.get("FINAL_EVAL_GCD")),
            "score": clean(r.get("SCORE_TXT")),
            "feedback": clean(r.get("FEEDBACK_CONTENT")),
        }
        for r in rows
    ]


def pick_report_list(responses):
    """조회 한 번에 응답이 여러 개 온다. 양식 칸 정의에도 FORM_ITEM_NM이 있어서
    학기 열(TERM_GCD_NM)이 있는 것만 보고서 목록으로 본다."""
    return next((d for d in reversed(responses) if d and "TERM_GCD_NM" in d[0]), [])


def missing_forms(reports):
    done = {r["form"] for r in reports}
    return [f for f in REPORT_FORMS if f not in done]


async def _page():
    """메인 화면을 새로 연다. 로그인돼 있지 않으면 예외."""
    global _ctx
    if _ctx is not None and not _ctx.pages:  # 사용자가 창을 닫았으면 다시 띄운다
        _ctx = None
    if _ctx is None:
        from playwright.async_api import async_playwright

        pw = await async_playwright().start()
        # 설치된 크롬을 별도 프로필로 띄운다(브라우저를 따로 내려받지 않음).
        _ctx = await pw.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False
        )
    page = _ctx.pages[0] if _ctx.pages else await _ctx.new_page()
    await page.goto(BASE)
    await page.wait_for_timeout(2500)
    # 로그인 화면도 주소는 main.do라서 비밀번호 칸으로 판별한다.
    if await page.locator("input[type=password]").first.is_visible():
        raise RuntimeError("로그인 필요: 열린 크롬 창에서 의대학사에 로그인한 뒤 다시 호출하세요.")
    return page


async def _open(page, pgm):
    """메뉴 링크를 눌러 화면을 열고, 그동안 온 조회 응답을 모은다."""
    got = []

    async def on_response(resp):
        if resp.url.endswith("bindProc.do"):
            try:
                data = (await resp.json()).get("data")
            except Exception:
                return
            if isinstance(data, list):
                got.append(data)

    page.on("response", on_response)
    link = page.locator(f"#_{pgm}")
    await link.wait_for(state="attached")  # 메뉴는 화면보다 몇 초 늦게 그려진다
    # 접힌 하위 메뉴는 보이지 않아 일반 클릭이 안 되므로 DOM 클릭을 쓴다.
    await link.evaluate("e => e.click()")
    await page.wait_for_timeout(3000)
    return got


async def _status():
    async with _lock:
        try:
            await _page()
        except RuntimeError as e:
            return {"logged_in": False, "hint": str(e)}
        return {"logged_in": True}


async def _list_reports(year=None, term="2학기"):
    async with _lock:
        page = await _page()
        got = await _open(page, REPORT_PGM)
        del got[:]  # 화면이 열리며 자동 조회된 것은 버리고 조건을 맞춰 다시 조회
        if year:
            box = page.locator(f'input[id$="{REPORT_PGM}_body_SCH_SYEAR___input"]')
            await box.fill(str(year))
            await box.press("Tab")
        await page.locator(f'select[id$="{REPORT_PGM}_body_SCH_TERM_GCD"]').select_option(label=term)
        await page.locator(f'input[id*="{REPORT_PGM}_body"][id$="udcSearchBtn"]').click()
        await page.wait_for_timeout(2500)
        return normalize_reports(pick_report_list(got))


async def _get_study_plan():
    async with _lock:
        page = await _page()
        got = await _open(page, PLAN_PGM)
        # shortcut: 응답 행을 가공 없이 돌려준다. 값이 채워진 응답을 아직 못 봐서
        # 열 이름을 모른다. 한 번 저장한 뒤 응답을 보고 normalize 함수를 붙일 것.
        return [d for d in got if d]


def serve():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("pnumed-portfolio")

    @mcp.tool()
    async def status() -> dict:
        """의대학사 로그인 여부. 창이 없으면 크롬 창을 띄운다."""
        return await _status()

    @mcp.tool()
    async def list_reports(year: int | None = None, term: str = "2학기") -> list[dict]:
        """임상실습 활동성과 보고서 목록과 평가·피드백. term은 1학기 또는 2학기."""
        return await _list_reports(year, term)

    @mcp.tool()
    async def get_study_plan() -> list:
        """학업계획 및 성찰보고서 화면의 조회 응답(가공 전)."""
        return await _get_study_plan()

    @mcp.tool()
    async def get_todo(year: int | None = None, term: str = "2학기") -> dict:
        """해당 학기 보고서 5종 중 아직 없는 양식."""
        reports = await _list_reports(year, term)
        return {"term": term, "submitted": [r["form"] for r in reports],
                "missing": missing_forms(reports)}

    mcp.run()


def selftest():
    rows = [
        {"REPORT_NO": "1", "FORM_ITEM_NM": REPORT_FORMS[0], "SYEAR": "2026",
         "TERM_GCD_NM": "2학기", "FINAL_EVAL_GCD": "", "SCORE_TXT": "null",
         "FEEDBACK_CONTENT": "null"},
        {"REPORT_NO": "2", "FORM_ITEM_NM": REPORT_FORMS[4], "SYEAR": "2026",
         "TERM_GCD_NM": "2학기", "FINAL_EVAL_GCD": "도달", "SCORE_TXT": "90",
         "FEEDBACK_CONTENT": "좋음"},
    ]
    reps = normalize_reports(rows)
    assert reps[0]["score"] is None and reps[0]["feedback"] is None and reps[0]["final_eval"] is None
    assert reps[1]["score"] == "90" and reps[1]["feedback"] == "좋음"
    assert missing_forms(reps) == REPORT_FORMS[1:4]
    assert missing_forms([]) == REPORT_FORMS
    field_defs = [{"FORM_ITEM_NM": "실습기간", "SYEAR": "2026", "REPORT_NO": 1}]
    assert pick_report_list([rows, field_defs]) == rows  # 실제로 났던 오류
    assert pick_report_list([field_defs]) == [] and pick_report_list([[], rows]) == rows
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--status" in sys.argv:  # 창을 띄워 로그인 여부만 확인
        async def once():
            print(await _status(), flush=True)
            await _ctx.close()
        asyncio.run(once())
    elif "--reports" in sys.argv:  # 창에서 로그인하기를 3분까지 기다렸다가 실제 조회 확인
        async def live():
            try:
                await _page()
            except RuntimeError:
                # 새로고침하면 입력 중인 로그인이 지워지므로 비밀번호 칸이 사라지기만 기다린다.
                print("크롬 창에서 로그인하세요 (3분 대기)", flush=True)
                await _ctx.pages[0].locator("input[type=password]").first.wait_for(
                    state="hidden", timeout=180_000)
            out = await _list_reports()
            print(out, flush=True)
            await _ctx.close()
        asyncio.run(live())
    else:
        serve()
