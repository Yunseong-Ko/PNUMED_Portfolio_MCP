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
import re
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
_pending = None  # fill_report가 채워 두고 아직 저장하지 않은 양식 이름
BODY = f"{REPORT_PGM}_body"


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


def pick_field_defs(responses):
    """양식을 고르면 오는 칸 정의(칸 코드·이름·종류)."""
    return next((d for d in reversed(responses) if d and "FORM_ITEM_TYPE_GCD" in d[0]), [])


def match_fields(defs, fields):
    """{칸 이름: 값}을 {칸 코드: 값}으로. 이름은 정확히 같거나 유일한 앞부분이면 된다
    (예: "주소" -> "주소 C.C"). 못 찾은 이름은 따로 돌려준다."""
    names = {r["FORM_ITEM_CD"]: r["FORM_ITEM_NM"].strip() for r in defs
             if r.get("CHOICE_ITEM_YN") != "Y"}  # 선택지 행은 칸이 아니다
    out, unknown = {}, []
    for label, value in fields.items():
        hit = [c for c, n in names.items() if n == label.strip()]
        if not hit:
            hit = [c for c, n in names.items() if n.startswith(label.strip())]
        if len(hit) == 1:
            out[hit[0]] = value
        else:
            unknown.append(label)
    return out, unknown


def identifier_hits(fields):
    """환자 식별정보로 보이는 값: 7자리 이상 숫자열(등록번호)이나 주민등록번호 꼴."""
    pat = re.compile(r"\d{7,}|\d{6}\s*-\s*\d{7}")
    return [k for k, v in fields.items() if isinstance(v, str) and pat.search(v)]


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
        _ctx.on("response", _on_response)
    page = _ctx.pages[0] if _ctx.pages else await _ctx.new_page()
    await page.goto(BASE)
    await page.wait_for_timeout(2500)
    # 로그인 화면도 주소는 main.do라서 비밀번호 칸으로 판별한다.
    if await page.locator("input[type=password]").first.is_visible():
        raise RuntimeError("로그인 필요: 열린 크롬 창에서 의대학사에 로그인한 뒤 다시 호출하세요.")
    return page


_got = []  # bindProc.do 응답의 data. 동작 전에 비우고 동작 후에 읽는다.


async def _on_response(resp):
    if resp.url.endswith("bindProc.do"):
        try:
            data = (await resp.json()).get("data")
        except Exception:
            return
        if isinstance(data, list):
            _got.append(data)


async def _open(page, pgm):
    """메뉴 링크를 눌러 화면을 연다."""
    link = page.locator(f"#_{pgm}")
    await link.wait_for(state="attached")  # 메뉴는 화면보다 몇 초 늦게 그려진다
    # 접힌 하위 메뉴는 보이지 않아 일반 클릭이 안 되므로 DOM 클릭을 쓴다.
    await link.evaluate("e => e.click()")
    await page.wait_for_timeout(3000)


async def _status():
    async with _lock:
        try:
            await _page()
        except RuntimeError as e:
            return {"logged_in": False, "hint": str(e)}
        return {"logged_in": True}


def _btn(name):
    return f'input[id*="{BODY}"][id$="udc{name}Btn"]'


async def _search(page, year, term):
    """보고서 화면을 열고 학년도·학기로 조회한다. 목록 행을 돌려준다."""
    global _pending
    _pending = None  # 화면을 새로 열면 저장 안 한 입력은 사라진다
    await _open(page, REPORT_PGM)
    if year:
        box = page.locator(f'input[id$="{BODY}_SCH_SYEAR___input"]')
        await box.fill(str(year))
        await box.press("Tab")
    await page.locator(f'select[id$="{BODY}_SCH_TERM_GCD"]').select_option(label=term)
    del _got[:]
    await page.locator(_btn("Search")).click()
    await page.wait_for_timeout(2500)
    return pick_report_list(_got)


async def _list_reports(year=None, term="2학기"):
    async with _lock:
        return normalize_reports(await _search(await _page(), year, term))


async def _fill_report(form, fields, year=None, term="2학기"):
    global _pending
    bad = identifier_hits(fields)
    if bad:
        raise ValueError(f"환자 식별정보로 보이는 숫자가 있어 입력하지 않음: {bad}")
    async with _lock:
        page = await _page()
        await _search(page, year, term)
        await page.locator(_btn("New")).click()
        del _got[:]
        await page.locator(f'select[id$="{BODY}_FORM_ITEM_CD"]').select_option(label=form)
        await page.wait_for_timeout(2500)
        defs = pick_field_defs(_got)
        if not defs:
            raise RuntimeError("양식 칸 정의 응답을 받지 못함. 저장하지 않았음.")
        by_code, unknown = match_fields(defs, fields)
        filled = {}
        for code, value in by_code.items():
            el = page.locator(f'[id*="{BODY}"][id$="form_{code}"]')
            kind = await el.evaluate("e => e.tagName === 'SELECT' ? 'select' : e.type")
            if kind == "select":
                await el.select_option(label=value)
                filled[code] = await el.evaluate("e => e.options[e.selectedIndex].text")
            elif kind == "checkbox":
                await el.set_checked(bool(value))
                filled[code] = await el.is_checked()
            else:
                await el.fill(str(value))
                await el.blur()  # 화면 쪽 값 반영은 포커스가 빠질 때 일어난다
                filled[code] = len(await el.input_value())
        names = {r["FORM_ITEM_CD"]: r["FORM_ITEM_NM"].strip() for r in defs}
        required = [names[r["FORM_ITEM_CD"]] for r in defs
                    if r.get("ESSENTIAL_FG") == "Y" and r.get("CHOICE_ITEM_YN") != "Y"
                    and r["FORM_ITEM_CD"] not in by_code]
        _pending = form
        return {"form": form, "saved": False,
                "filled": {names[c]: v for c, v in filled.items()},  # 글 칸은 들어간 글자 수
                "unknown_fields": unknown, "required_not_filled": required,
                "next": "내용을 확인한 뒤 save_current를 호출해야 저장된다."}


async def _save_current():
    global _pending
    async with _lock:
        if not _pending:
            raise RuntimeError("저장할 입력이 없음. fill_report를 먼저 호출할 것.")
        page = _ctx.pages[0]  # 새로 열면 입력이 사라지므로 그대로 쓴다
        msg = page.locator('[id$="tbx_Message"]:visible').last
        del _got[:]
        await page.locator(_btn("Save")).click()
        await msg.wait_for(timeout=5000)
        asked = (await msg.inner_text()).strip()
        if "저장하시겠습니까" not in asked:  # 필수 칸 누락 등 사이트의 거절 안내
            return {"saved": False, "message": asked}
        await page.locator('input[id$="btn_Yes_udc_btn"]:visible').last.click()
        await page.wait_for_timeout(2500)
        result = (await msg.inner_text()).strip()
        await page.locator('input[id$="_udc_btn"][value="확인"]:visible').last.click()
        ok = "처리" in result
        if ok:
            _pending = None
        await page.wait_for_timeout(2000)
        return {"saved": ok, "message": result,
                "reports": normalize_reports(pick_report_list(_got))}


async def _get_study_plan():
    async with _lock:
        page = await _page()
        del _got[:]
        await _open(page, PLAN_PGM)
        # shortcut: 응답 행을 가공 없이 돌려준다. 값이 채워진 응답을 아직 못 봐서
        # 열 이름을 모른다. 한 번 저장한 뒤 응답을 보고 normalize 함수를 붙일 것.
        return [d for d in _got if d]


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

    @mcp.tool()
    async def fill_report(form: str, fields: dict, year: int | None = None,
                          term: str = "2학기") -> dict:
        """새 보고서를 만들어 칸을 채운다. 저장은 하지 않는다.
        form: 초진기록지(외래, 예진, 입원) / 경과기록지(SOAP) / 수술참여기록지 /
        환자안전 사례 성찰보고서 / 의료윤리 사례 성찰보고서.
        fields: {칸 이름: 값}. 글 칸은 문자열, 선택 칸은 선택지 글자, 체크 칸은 true.
        환자 이름·등록번호·정확한 날짜는 넣지 말 것."""
        return await _fill_report(form, fields, year, term)

    @mcp.tool()
    async def save_current() -> dict:
        """fill_report로 채운 보고서를 저장한다. 사용자가 저장을 승인한 뒤에만 호출."""
        return await _save_current()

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
    defs = [
        {"FORM_ITEM_CD": "F00068", "FORM_ITEM_NM": "주소 C.C", "CHOICE_ITEM_YN": "N"},
        {"FORM_ITEM_CD": "F00065", "FORM_ITEM_NM": "주진단명", "CHOICE_ITEM_YN": "N"},
        {"FORM_ITEM_CD": "F00064", "FORM_ITEM_NM": "임상표현", "CHOICE_ITEM_YN": "N"},
        {"FORM_ITEM_CD": "F00299", "FORM_ITEM_NM": "가슴통증", "CHOICE_ITEM_YN": "Y"},
    ]
    assert pick_field_defs([rows, [dict(d, FORM_ITEM_TYPE_GCD="null") for d in defs]])
    assert pick_field_defs([rows]) == []
    got, unknown = match_fields(defs, {"주소": "요통", "임상표현": "가슴통증", "없는칸": "x", "주": "y"})
    assert got == {"F00068": "요통", "F00064": "가슴통증"}
    assert unknown == ["없는칸", "주"]  # "주"는 두 칸에 걸려 모호하므로 거절
    assert identifier_hits({"a": "등록번호 12345678", "b": "2026.10.19 ~ 10.30", "c": True}) == ["a"]
    assert identifier_hits({"a": "900101-1234567"}) == ["a"]
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--status" in sys.argv:  # 창을 띄워 로그인 여부만 확인
        async def once():
            print(await _status(), flush=True)
            await _ctx.close()
        asyncio.run(once())
    elif "--reports" in sys.argv or "--filltest" in sys.argv:  # 창에서 로그인하기를 3분까지 기다렸다가 실제 조회 확인
        async def live():
            try:
                await _page()
            except RuntimeError:
                # 새로고침하면 입력 중인 로그인이 지워지므로 비밀번호 칸이 사라지기만 기다린다.
                print("크롬 창에서 로그인하세요 (3분 대기)", flush=True)
                await _ctx.pages[0].locator("input[type=password]").first.wait_for(
                    state="hidden", timeout=180_000)
            print(await _list_reports(), flush=True)
            if "--filltest" in sys.argv:  # 새 행에 채워 보기만 하고 저장하지 않는다
                print(await _fill_report("경과기록지(SOAP)", {
                    "실습기간": "2026.01.01 ~ 01.02", "임상표현": "기타", "연령": "70대",
                    "주관적": "입력 시험 1줄\n입력 시험 2줄", "성찰": "입력 시험"}), flush=True)
                await _ctx.pages[0].wait_for_timeout(20_000)  # 눈으로 볼 시간
            await _ctx.close()
        asyncio.run(live())
    else:
        serve()
