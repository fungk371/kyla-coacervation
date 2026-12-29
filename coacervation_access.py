"""Who may use the app on BeautyFast.

BeautyFast signs users in and passes their identity to the app in the
X-User-Email header (the same identity GET /auth/user reports).

Roles
  admin   full access (Manage data, uploads, deletes, QC, Nexus push)
  viewer  read-only: Analyze / Sample Lookup / Performance Library plotting
  (none)  blocked

Settings (environment variables, comma-separated emails):
  COACERVATION_ADMINS   default "fung.k.1@pg.com"
  COACERVATION_VIEWERS  default "*" (every signed-in P&G user may view and plot;
                        admins are unchanged); set a comma-separated email
                        list to restrict viewing, or "" to allow admins only.
Running locally (loopback request, no proxy headers) is treated as admin.
"""
import os

from flask import jsonify, request

ADMIN_ONLY_GET = {"/export_nexus", "/clean", "/clean_files", "/clean_data", "/naming/check", "/quality/check"}
ADMIN_ONLY_STUDY_GET = ("/package",)

# POST routes that only read data or compute plots, so viewers may use them.
VIEWER_POST = {
    "/analyze", "/analyze_raw", "/export_flex", "/library", "/small_multiples", "/compare",
    "/deposition_plot", "/nexus_lookup", "/nexus_batch_report",
    "/formula_composition", "/batch_overview", "/samples_by_ingredient",
    "/composition_lookup", "/trends", "/mintel_lookup", "/lasentec_plot",
    "/lasentec_correlate", "/ipct_plot", "/ipct_lasentec_correlate",
    "/consumer_correlate", "/auc_bars", "/auc_curve", "/phase_plot",
    "/phase_kinetics", "/phase_metrics", "/phase_compare",
    "/viscosity/list", "/viscosity/pending/list", "/perf_correlate",
    "/compare_table", "/compare_correlate", "/compare_scatter", "/compare_hypothesis", "/compare_predict", "/compare_next", "/perf_view",
    "/voc/sentiment", "/voc/find_samples", "/voc/lab_summary", "/voc/correlate",
}
VIEWER_POST_PREFIXES = ("/perf/", "/lookup/")


def _emails(value):
    return {e.strip().lower() for e in (value or "").split(",") if e.strip()}


def _admins():
    return _emails(os.environ.get("COACERVATION_ADMINS", "fung.k.1@pg.com"))


def _viewers():
    return os.environ.get("COACERVATION_VIEWERS", "*").strip()


def current_email():
    return (request.headers.get("X-User-Email") or "").strip().lower()


def _is_local():
    proxied = request.headers.get("X-Forwarded-For") or request.headers.get("X-Forwarded-Prefix")
    return request.remote_addr in ("127.0.0.1", "::1") and not proxied


def current_role():
    email = current_email()
    if not email:
        return "admin" if _is_local() else None
    if email in _admins():
        return "admin"
    viewers = _viewers()
    if viewers == "*" or email in _emails(viewers):
        return "viewer"
    return None


def _viewer_may(method, path):
    if method in ("GET", "HEAD", "OPTIONS"):
        if path.startswith("/studies/") and path.endswith(ADMIN_ONLY_STUDY_GET):
            return False
        return path not in ADMIN_ONLY_GET
    return path in VIEWER_POST or path.startswith(VIEWER_POST_PREFIXES)


def install(app):
    @app.before_request
    def _check_access():
        path = request.path
        if path.startswith("/static/"):
            return None
        role = current_role()
        if role == "admin":
            return None
        if role == "viewer":
            if _viewer_may(request.method, path):
                return None
            return jsonify(error="This action is limited to the app owner."), 403
        if not current_email() and path == "/":
            return "Sign-in required.", 200  # keeps platform health checks passing without exposing data
        return jsonify(error="You do not have access to this app. Ask the owner to add you."), 403

    @app.route("/api/me")
    def api_me():
        return jsonify(email=current_email(), role=current_role())
