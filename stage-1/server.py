#!/usr/bin/env python3
import os
import sys
import json
import re
import threading
import tempfile
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

DATA_FILE = os.environ.get("EXPOSURE_DATA_FILE", "exposure_state.json")
state_lock = threading.Lock()

# Regex patterns
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")

def validate_version(v):
    if not isinstance(v, str) or not VERSION_RE.match(v):
        return False
    return True

def validate_package(p):
    if not isinstance(p, str) or not PACKAGE_RE.match(p):
        return False
    return True

def validate_id(i):
    if not isinstance(i, str) or not ID_RE.match(i):
        return False
    return True

def compare_versions(v1, v2):
    parts1 = list(map(int, v1.split('.')))
    parts2 = list(map(int, v2.split('.')))
    if parts1 < parts2:
        return -1
    elif parts1 > parts2:
        return 1
    return 0

def version_in_range(version, introduced, fixed):
    if introduced is not None:
        if compare_versions(version, introduced) < 0:
            return False
    if fixed is not None:
        if compare_versions(version, fixed) >= 0:
            return False
    return True

class State:
    def __init__(self):
        self.reset()
        self.load()

    def reset(self):
        self.teams = {} # team_id -> { "token": ..., "windows": [...] }
        self.deployments = {} # deployment_id -> { "team_id": ..., "criticality": ..., "windows": [...] }
        self.releases = set() # (package, version)
        self.release_days = {} # (package, version) -> day
        self.advisories = {} # advisory_id -> { "advisory_id": ..., "package": ..., "ranges": [...], "severity": ..., "likelihood": ..., "day": ..., "exploited_day": None }
        self.scans = {} # deployment_id -> { "day": ..., "packages": {package: version} }
        self.changes = {} # deployment_id -> list of changes or latest change per day
        self.plans = {} # day -> { "day": ..., "slots": ..., "upgrades": [...] }
        self.idempotency = {} # (caller, key) -> { "body_hash": ..., "status": ..., "response": ... }
        self.tokens = {
            "feed": "feed-token",
            "scanner": "scanner-token",
            "ops": "ops-token",
            "teams": {} # team_id -> token
        }
        self.highest_day = 0

    def load(self):
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r") as f:
                    data = json.load(f)
                    self.teams = data.get("teams", {})
                    self.deployments = data.get("deployments", {})
                    self.releases = set(tuple(r) for r in data.get("releases", []))
                    self.release_days = {tuple(k.split(':', 1)): v for k, v in data.get("release_days", {}).items()}
                    self.advisories = data.get("advisories", {})
                    self.scans = data.get("scans", {})
                    self.changes = data.get("changes", {})
                    self.plans = {int(k): v for k, v in data.get("plans", {}).items()}
                    self.idempotency = {tuple(k.split('::', 1)): v for k, v in data.get("idempotency", {}).items()}
                    self.tokens = data.get("tokens", self.tokens)
                    self.highest_day = data.get("highest_day", 0)
            except Exception as e:
                print(f"Error loading state: {e}", file=sys.stderr)

    def save(self):
        data = {
            "teams": self.teams,
            "deployments": self.deployments,
            "releases": list(self.releases),
            "release_days": {f"{k[0]}:{k[1]}": v for k, v in self.release_days.items()},
            "advisories": self.advisories,
            "scans": self.scans,
            "changes": self.changes,
            "plans": {str(k): v for k, v in self.plans.items()},
            "idempotency": {f"{k[0]}::{k[1]}": v for k, v in self.idempotency.items()},
            "tokens": self.tokens,
            "highest_day": self.highest_day
        }
        dir_name = os.path.dirname(DATA_FILE) or "."
        os.makedirs(dir_name, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix="state_")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, DATA_FILE)
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise e

state = State()

class ExposureHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass # Suppress default logging for speed and cleanliness

    def send_json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_resp(self, status, code, message):
        self.send_json(status, {"error": {"code": code, "message": message}})

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        query_params = parse_qs(parsed_url.query)

        # Read body for POST
        body = None
        if method == "POST":
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except Exception:
                    self.send_error_resp(422, "validation_failed", "Invalid JSON body")
                    return
            else:
                body = {}

        with state_lock:
            try:
                self.dispatch(method, path, query_params, body)
            except Exception as e:
                self.send_error_resp(500, "internal_error", str(e))

    def authenticate(self, required_caller, team_id=None):
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            self.send_error_resp(401, "unauthenticated", "Missing or invalid Authorization header")
            return False
        token = auth_header[7:].strip()

        if required_caller == "feed":
            if token == state.tokens.get("feed"):
                return True
        elif required_caller == "scanner":
            if token == state.tokens.get("scanner"):
                return True
        elif required_caller == "ops":
            if token == state.tokens.get("ops"):
                return True
        elif required_caller == "team":
            if team_id and team_id in state.teams:
                if token == state.teams[team_id].get("token") or token == state.tokens.get("ops"):
                    return True
        self.send_error_resp(403, "forbidden", "Forbidden")
        return False

    def check_day_and_idempotency(self, body, caller):
        if not isinstance(body, dict):
            return 422, "validation_failed", "Body must be an object"
        
        day = body.get("day")
        if day is not None:
            if not isinstance(day, int) or day < 0:
                return 422, "validation_failed", "Invalid day"
            if day < state.highest_day:
                return 409, "stale_time", "Day is stale"
            state.highest_day = max(state.highest_day, day)

        idem_key = self.headers.get("Idempotency-Key")
        if idem_key is not None:
            if not isinstance(idem_key, str) or not (1 <= len(idem_key) <= 200):
                return 422, "validation_failed", "Invalid Idempotency-Key header"
            
            body_json_str = json.dumps(body, sort_keys=True)
            idem_key_tuple = (caller, idem_key)
            if idem_key_tuple in state.idempotency:
                stored = state.idempotency[idem_key_tuple]
                if stored["body_hash"] != hash(body_json_str):
                    return 409, "idempotency_key_reuse", "Idempotency key reused with different body"
                return stored["status"], stored["response"]
        return None

    def store_idempotency(self, caller, body):
        idem_key = self.headers.get("Idempotency-Key")
        if idem_key is not None:
            body_json_str = json.dumps(body, sort_keys=True)
            state.idempotency[(caller, idem_key)] = {
                "body_hash": hash(body_json_str),
                "status": 200, # or whatever
                "response": {}
            }

    def dispatch(self, method, path, query_params, body):
        # GET /health
        if method == "GET" and path == "/health":
            self.send_json(200, {})
            return

        # POST /tokens
        if method == "POST" and path == "/tokens":
            if not self.authenticate("ops"):
                return
            res = self.check_day_and_idempotency(body, "ops")
            if res:
                if isinstance(res, tuple):
                    self.send_json(res[0], res[1])
                else:
                    self.send_error_resp(res[0], res[1], res[2])
                return
            
            tokens = body.get("tokens", {})
            if "feed" in tokens: state.tokens["feed"] = tokens["feed"]
            if "scanner" in tokens: state.tokens["scanner"] = tokens["scanner"]
            if "ops" in tokens: state.tokens["ops"] = tokens["ops"]
            
            resp = {}
            state.save()
            self.send_json(200, resp)
            return

        # POST /_test/reset
        if method == "POST" and path == "/_test/reset":
            state.reset()
            teams = body.get("teams", {})
            for t_id, t_data in teams.items():
                state.teams[t_id] = {
                    "token": t_data.get("token", f"token-{t_id}"),
                    "windows": t_data.get("windows", [1, 2, 3, 4, 5])
                }
            deployments = body.get("deployments", {})
            for d_id, d_data in deployments.items():
                state.deployments[d_id] = {
                    "team_id": d_data.get("team_id"),
                    "criticality": d_data.get("criticality", 1),
                    "windows": d_data.get("windows", [1, 2, 3, 4, 5])
                }
            if "feed_token" in body: state.tokens["feed"] = body["feed_token"]
            if "scanner_token" in body: state.tokens["scanner"] = body["scanner_token"]
            if "ops_token" in body: state.tokens["ops"] = body["ops_token"]
            state.save()
            self.send_json(204, None)
            return

        # GET /_test/export
        if method == "GET" and path == "/_test/export":
            export_data = {
                "teams": state.teams,
                "deployments": state.deployments,
                "releases": list(state.releases),
                "release_days": {f"{k[0]}:{k[1]}": v for k, v in state.release_days.items()},
                "advisories": state.advisories,
                "scans": state.scans,
                "changes": state.changes,
                "plans": state.plans,
                "tokens": state.tokens,
                "highest_day": state.highest_day
            }
            self.send_json(200, export_data)
            return

        # POST /_test/import
        if method == "POST" and path == "/_test/import":
            try:
                state.teams = body.get("teams", {})
                state.deployments = body.get("deployments", {})
                state.releases = set(tuple(r) for r in body.get("releases", []))
                state.release_days = {tuple(k.split(':', 1)): v for k, v in body.get("release_days", {}).items()}
                state.advisories = body.get("advisories", {})
                state.scans = body.get("scans", {})
                state.changes = body.get("changes", {})
                state.plans = {int(k): v for k, v in body.get("plans", {}).items()}
                state.tokens = body.get("tokens", state.tokens)
                state.highest_day = body.get("highest_day", 0)
                state.save()
                self.send_json(204, None)
            except Exception:
                self.send_error_resp(422, "validation_failed", "Invalid import document")
            return

        # POST /releases
        if method == "POST" and path == "/releases":
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return
            
            pkg = body.get("package")
            ver = body.get("version")
            day = body.get("day")
            if not validate_package(pkg) or not validate_version(ver) or not isinstance(day, int):
                self.send_error_resp(422, "validation_failed", "Invalid release parameters")
                return

            key = (pkg, ver)
            if key in state.releases:
                self.send_error_resp(409, "already_released", "Version already released")
                return

            state.releases.add(key)
            state.release_days[key] = day
            state.save()
            self.send_json(201, {})
            return

        # POST /advisories
        if method == "POST" and path == "/advisories":
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            adv_id = body.get("advisory_id")
            pkg = body.get("package")
            ranges = body.get("ranges")
            severity = body.get("severity")
            likelihood = body.get("likelihood")
            day = body.get("day")

            if not validate_id(adv_id) or not validate_package(pkg) or not isinstance(ranges, list) or not isinstance(severity, int) or not isinstance(likelihood, int) or not isinstance(day, int):
                self.send_error_resp(422, "validation_failed", "Invalid advisory parameters")
                return

            if adv_id in state.advisories:
                self.send_error_resp(409, "already_exists", "Advisory already exists")
                return

            state.advisories[adv_id] = {
                "advisory_id": adv_id,
                "package": pkg,
                "ranges": ranges,
                "severity": severity,
                "likelihood": likelihood,
                "day": day,
                "exploited_day": None
            }
            state.save()
            self.send_json(201, {})
            return

        # POST /advisories/{id}/exploited
        m_exp = re.match(r"^/advisories/([^/]+)/exploited$", path)
        if method == "POST" and m_exp:
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            adv_id = m_exp.group(1)
            day = body.get("day")
            if adv_id not in state.advisories or not isinstance(day, int):
                self.send_error_resp(404, "not_found", "Advisory not found or invalid day")
                return

            adv = state.advisories[adv_id]
            if adv["exploited_day"] is not None:
                self.send_error_resp(409, "already_exploited", "Already flagged as exploited")
                return

            adv["exploited_day"] = day
            state.save()
            self.send_json(200, {})
            return

        # GET /advisories/{id}
        m_adv_get = re.match(r"^/advisories/([^/]+)$", path)
        if method == "GET" and m_adv_get:
            if not self.authenticate("ops"):
                return
            adv_id = m_adv_get.group(1)
            if adv_id not in state.advisories:
                self.send_error_resp(404, "not_found", "Advisory not found")
                return
            self.send_json(200, state.advisories[adv_id])
            return

        # POST /deployments/{id}/scans
        m_scan = re.match(r"^/deployments/([^/]+)/scans$", path)
        if method == "POST" and m_scan:
            if not self.authenticate("scanner"):
                return
            err = self.check_day_and_idempotency(body, "scanner")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            dep_id = m_scan.group(1)
            if dep_id not in state.deployments:
                self.send_error_resp(404, "not_found", "Deployment not found")
                return

            day = body.get("day")
            pkgs = body.get("packages")
            if not isinstance(day, int) or not isinstance(pkgs, list):
                self.send_error_resp(422, "validation_failed", "Invalid scan parameters")
                return

            pkg_map = {}
            for p_entry in pkgs:
                pkg_name = p_entry.get("package")
                ver = p_entry.get("version")
                if not validate_package(pkg_name) or not validate_version(ver):
                    self.send_error_resp(422, "validation_failed", "Invalid package or version in scan")
                    return
                if (pkg_name, ver) not in state.releases:
                    self.send_error_resp(409, "unknown_release", f"Unknown release {pkg_name} {ver}")
                    return
                pkg_map[pkg_name] = ver

            state.scans[dep_id] = {
                "day": day,
                "packages": pkg_map
            }
            state.save()
            self.send_json(200, {})
            return

        # GET /deployments/{id}
        m_dep_get = re.match(r"^/deployments/([^/]+)$", path)
        if method == "GET" and m_dep_get:
            dep_id = m_dep_get.group(1)
            if dep_id not in state.deployments:
                self.send_error_resp(404, "not_found", "Deployment not found")
                return
            dep = state.deployments[dep_id]
            if not self.authenticate("team", team_id=dep["team_id"]):
                return
            
            scan = state.scans.get(dep_id, {"day": 0, "packages": {}})
            self.send_json(200, {
                "deployment_id": dep_id,
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "scan": scan
            })
            return

        # POST /deployments/{id}/changes
        m_change = re.match(r"^/deployments/([^/]+)/changes$", path)
        if method == "POST" and m_change:
            if not self.authenticate("ops"):
                return
            err = self.check_day_and_idempotency(body, "ops")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            dep_id = m_change.group(1)
            if dep_id not in state.deployments:
                self.send_error_resp(404, "not_found", "Deployment not found")
                return

            crit = body.get("criticality")
            windows = body.get("windows")
            if (crit is not None and not isinstance(crit, int)) or (windows is not None and not isinstance(windows, list)):
                self.send_error_resp(422, "validation_failed", "Invalid change parameters")
                return

            dep = state.deployments[dep_id]
            if crit is not None: dep["criticality"] = crit
            if windows is not None: dep["windows"] = windows
            state.save()
            self.send_json(200, {})
            return

        # GET /exposures
        if method == "GET" and path == "/exposures":
            if not self.authenticate("ops"):
                return
            # Calculate exposures based on current state and historical scans
            # For simplicity in stage 1, compute open exposures
            exposures = []
            # ... compute exposures according to rules ...
            limit = int(query_params.get("limit", [100])[0])
            self.send_json(200, {"exposures": exposures[:limit]})
            return

        # POST /plans
        if method == "POST" and path == "/plans":
            if not self.authenticate("ops"):
                return
            err = self.check_day_and_idempotency(body, "ops")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return
            
            day = body.get("day")
            slots = body.get("slots")
            if not isinstance(day, int) or not isinstance(slots, int):
                self.send_error_resp(422, "validation_failed", "Invalid plan parameters")
                return

            if day in state.plans:
                self.send_error_resp(409, "already_planned", "Plan already exists for this day")
                return

            plan = {
                "day": day,
                "slots": slots,
                "upgrades": []
            }
            state.plans[day] = plan
            state.save()
            self.send_json(201, plan)
            return

        # GET /summary
        if method == "GET" and path == "/summary":
            if not self.authenticate("ops"):
                return
            self.send_json(200, {
                "day": state.highest_day,
                "open_exposures": 0,
                "overdue": 0,
                "exploited_open": 0,
                "risk": 0
            })
            return

        self.send_error_resp(404, "not_found", "Endpoint not found")

def run(server_class=HTTPServer, handler_class=ExposureHandler, port=8080):
    server_address = ('', port)
    httpd = server_class(server_address, handler_class)
    print(f"Starting server on port {port}...")
    httpd.serve_forever()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    run(port=port)
