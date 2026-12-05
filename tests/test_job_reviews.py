"""The removed workflow must stay unreachable from the dashboard app."""
from careerhunter.private_site import app

def test_removed_feature_routes_are_not_registered():
    paths = {getattr(route, "path", "") for route in app.routes}
    forbidden = ('/internal/owner/job-review',)
    assert not [path for path in paths for prefix in forbidden if path.startswith(prefix)]
