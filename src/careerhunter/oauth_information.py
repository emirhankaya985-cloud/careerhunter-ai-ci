"""Public information for CareerHunter's scan-only service."""
from html import escape

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()

PAGES = {
    "/about": ("CareerHunter", """
<p>CareerHunter scans public job and internship listings, compares them with the
owner's career profile, and stores matching opportunities for review.</p>
<p>When an official listing explicitly says applications are accepted by email,
CareerHunter may record the listed corporate address and source link. The owner
reviews opportunities and applies independently.</p>
<p>With the owner's explicit authorization, CareerHunter may read a bounded set of recent recruitment messages to suggest classifications. It does not send email, request a CV, or submit applications through the dashboard.</p>
"""),
    "/privacy": ("CareerHunter Privacy Policy", """
<p>CareerHunter processes public job-listing information and the owner's profile
information to identify and rank relevant jobs and internships.</p>
<p>Verified application email addresses are recorded only when they appear in an
official listing next to an explicit instruction to apply by email. The listing
source is retained so the owner can verify the address.</p>
<p>Optional Gmail read-only access is limited to recent recruitment search results for private owner review. Message subjects, senders, dates and snippets are not persisted by this feature or published in logs; no messages are modified. It does not send email or store CV files through this feature.</p>
<p>Job availability and listing content are controlled by their publishers.
The owner can review stored profile and opportunity information through the
private dashboard.</p>
"""),
    "/terms": ("CareerHunter Terms of Use", """
<p>CareerHunter is a personal job and internship research tool. It reports
information found in public listings and profile matches, but does not guarantee
that an opportunity remains open or that the listing information is complete.</p>
<p>The owner is responsible for checking each source, application requirements,
and work eligibility and for submitting applications independently.</p>
<p>CareerHunter does not send correspondence or submit applications on the
owner's behalf.</p>
"""),
}


def render_information(path: str) -> str:
    title, content = PAGES[path]
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>" + escape(title) + "</title>"
        "<style>body{font:17px system-ui;line-height:1.65;max-width:760px;"
        "margin:48px auto;padding:0 22px;color:#172033}nav a{margin-right:18px}"
        "a{color:#1656a5}</style><nav><a href='/about'>About</a>"
        "<a href='/privacy'>Privacy</a><a href='/terms'>Terms</a></nav>"
        "<h1>" + escape(title) + "</h1>" + content + "</html>"
    )


@router.get("/about", response_class=HTMLResponse)
def about() -> HTMLResponse:
    return HTMLResponse(render_information("/about"))


@router.get("/privacy", response_class=HTMLResponse)
def privacy() -> HTMLResponse:
    return HTMLResponse(render_information("/privacy"))


@router.get("/terms", response_class=HTMLResponse)
def terms() -> HTMLResponse:
    return HTMLResponse(render_information("/terms"))
