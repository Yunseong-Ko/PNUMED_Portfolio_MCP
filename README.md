# PNUMED_Portfolio_MCP

부산대학교 의대학사(imedsis) 학생용 MCP 서버. 임상실습 보고서를 조회하고 새로 작성한다.

학교와 무관한 개인 도구다. 쓰기 전에 학교 시스템 이용 약관이 자동화 접근을 허용하는지 직접 확인할 것.

## 동작 방식

- 설치된 크롬을 별도 프로필(`~/.pnumed-portfolio-mcp/profile`)로 띄운다.
- 로그인은 그 창에서 사용자가 직접 한다. 서버는 비밀번호를 다루지 않는다.
- 조회는 화면을 열어 응답(JSON)을 읽는다.
- 작성은 채우기(`fill_report`)와 저장(`save_current`)이 나뉘어 있다. 채우기만으로는 저장되지 않는다.
- 기존 보고서 수정, 삭제, 설문 도구는 없다.
- 7자리 이상 숫자열이나 주민등록번호 꼴이 든 값은 입력을 거부한다.
- 세션은 30분이면 만료된다. 만료되면 도구가 "로그인 필요"를 돌려준다.

## 도구

| 도구 | 내용 |
|---|---|
| `status` | 로그인 여부 |
| `list_reports(year, term)` | 임상실습 활동성과 보고서 목록, 평가, 피드백 |
| `get_todo(year, term)` | 보고서 5종 중 아직 없는 양식 |
| `get_study_plan` | 학업계획 및 성찰보고서 조회 응답(가공 전) |
| `fill_report(form, fields, year, term)` | 새 보고서를 만들어 칸을 채움. 저장 안 함 |
| `save_current` | 방금 채운 보고서 저장 |

## 실행

[uv](https://docs.astral.sh/uv/)와 크롬이 필요하다. 의존성은 `server.py` 머리말에 적혀 있어 따로 설치하지 않는다.

```bash
claude mcp add pnumed-portfolio -- uv run /절대/경로/server.py
```

## 점검

```bash
uv run server.py --selftest   # 응답 가공 로직
uv run server.py --status     # 크롬 창을 띄워 로그인 판별
uv run server.py --reports    # 창에서 로그인하면 실제 보고서 목록 조회
uv run server.py --filltest   # 위에 더해 새 행에 시험 값을 채워 봄. 저장하지 않고 닫음
```

## 확인된 것과 아닌 것

- 확인: 자체 점검, 로그인 대기, 화면 열기, 조회 요청과 응답 수신.
- 미확인: 목록 응답 선별 수정 후의 실제 조회, 칸 채우기(`--filltest`), 저장, 체크 칸이 있는 양식(환자안전·의료윤리), 학년도 변경, 학업계획 응답의 열 이름.

## 주의

- 프로필 폴더에는 로그인 세션이 남는다. 공용 컴퓨터에서 쓰지 말 것.
- 조회 결과에는 본인의 학번·성적·피드백이 들어 있다. 저장소나 이슈에 붙이지 말 것.
