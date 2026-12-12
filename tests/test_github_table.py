from jobhunt.sources.github_table import parse_table


def test_parse_markdown_badge_and_html_tables():
    md = """
| Company | Role | Location | Apply | Date Posted |
|--------|------|----------|:-----:|--------------|
| Acme | Software Engineer Intern | Toronto, ON | [![Apply](https://img.shields.io/badge/-Apply-blue)](https://rbc.wd3.myworkdayjobs.com/Campus/job/Toronto/SWE_R_1) | Dec 10, 2026 |
| ↳ | Backend Co-op | Waterloo, ON | [![Apply](https://img.shields.io/badge/-Apply-blue)](https://jobs.ashbyhq.com/acme/11111111-2222-3333-4444-555555555555/application) | Dec 10, 2026 |
| ClosedCo | SWE Intern | Toronto, ON | Closed🔒 | Dec 9, 2026 |

## Another table

| Company | Position | Location | Salary | Posting | Age |
|---|---|---|---|---|---|
| <a href="https://example.com"><strong>BigTech</strong></a> | SWE Intern | Seattle, WA | $55/hr | <a href="https://job-boards.greenhouse.io/bigtech/jobs/999?utm_source=x"><img src="https://i.imgur.com/a.png"/></a> | 2d |
"""
    jobs = parse_table(md)
    assert [(j.company, j.title, j.key, j.internship) for j in jobs] == [
        ("Acme", "Software Engineer Intern", "workday:rbc:swe_r_1", True),
        ("Acme", "Backend Co-op", "ashby:11111111-2222-3333-4444-555555555555", True),
        ("BigTech", "SWE Intern", "greenhouse:999", True),
    ]
    assert jobs[0].published_at is not None and jobs[0].published_at.strftime("%Y-%m-%d") == "2026-12-10"
    assert jobs[2].url == "https://job-boards.greenhouse.io/bigtech/jobs/999"
    assert jobs[2].published_at is not None
