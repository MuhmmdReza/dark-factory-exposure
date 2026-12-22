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

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")
VALID_ECOSYSTEMS = {"plain", "wren", "heron", "crane"}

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

def validate_ecosystem(eco):
    if eco is None:
        return "plain"
    if not isinstance(eco, str) or eco not in VALID_ECOSYSTEMS:
        return None
    return eco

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
        self.teams = {}
        self.deployments = {}
        self.releases = set()
        self.release_days = {}
        self.release_requires = {}
        self.advisories = {} # adv_id -> dict
        self.yanks = set()
        self.freezes = {}
        self.scans = {} # deployment_id -> list of scan dicts {"day": ..., "packages": ...} or map
        self.acceptances = [] # list of {"deployment_id": ..., "advisory_id": ..., "from": ..., "until": ...}
        self.changes = {}
        self.plans = {}
        self.idempotency = {}
        self.tokens = {
            "feed": "feed-token",
            "scanner": "scanner-token",
            "ops": "ops-token",
            "teams": {}
        }
        self.highest_day = 0

    def load(self):
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r") as f:
                    data = json.load(f)
                    self.teams = data.get("teams", {})
                    self.deployments = data.get("deployments", {})
                    self.releases = set()
                    for r in data.get("releases", []):
                        if len(r) >= 3: self.releases.add((r[0], r[1], r[2]))
                        elif len(r) == 2: self.releases.add(("plain", r[0], r[1]))
                    self.release_days = {}
                    for k, v in data.get("release_days", {}).items():
                        parts = k.split(':')
                        if len(parts) >= 3: self.release_days[(parts[0], parts[1], parts[2])] = v
                        elif len(parts) == 2: self.release_days[("plain", parts[0], parts[1])] = v
                    self.release_requires = {}
                    for k, reqs in data.get("release_requires", {}).items():
                        parts = k.split(':')
                        if len(parts) >= 3: self.release_requires[(parts[0], parts[1], parts[2])] = reqs
                    self.advisories = data.get("advisories", {})
                    self.yanks = set()
                    for y in data.get("yanks", []):
                        if len(y) >= 3: self.yanks.add((y[0], y[1], y[2]))
                        elif len(y) == 2: self.yanks.add(("plain", y[0], y[1]))
                    self.freezes = data.get("freezes", {})
                    self.scans = data.get("scans", {})
                    self.acceptances = data.get("acceptances", [])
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
            "release_days": {f"{k[0]}:{k[1]}:{k[2]}": v for k, v in self.release_days.items()},
            "release_requires": {f"{k[0]}:{k[1]}:{k[2]}": reqs for k, reqs in self.release_requires.items()},
            "advisories": self.advisories,
            "yanks": list(self.yanks),
            "freezes": self.freezes,
            "scans": self.scans,
            "acceptances": self.acceptances,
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
        pass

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

    def store_idempotency(self, caller, body, status, response):
        idem_key = self.headers.get("Idempotency-Key")
        if idem_key is not None:
            body_json_str = json.dumps(body, sort_keys=True)
            state.idempotency[(caller, idem_key)] = {
                "body_hash": hash(body_json_str),
                "status": status,
                "response": response
            }

    def dispatch(self, method, path, query_params, body):
        if method == "GET" and path == "/health":
            self.send_json(200, {})
            return

        # POST /tokens
        if method == "POST" and path == "/tokens":
            if not self.authenticate("ops"):
                return
            err = self.check_day_and_idempotency(body, "ops")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return
            tokens = body.get("tokens", {})
            if "feed" in tokens: state.tokens["feed"] = tokens["feed"]
            if "scanner" in tokens: state.tokens["scanner"] = tokens["scanner"]
            if "ops" in tokens: state.tokens["ops"] = tokens["ops"]
            state.save()
            resp = {}
            self.store_idempotency("ops", body, 200, resp)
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
                "release_days": {f"{k[0]}:{k[1]}:{k[2]}": v for k, v in state.release_days.items()},
                "release_requires": {f"{k[0]}:{k[1]}:{k[2]}": reqs for k, reqs in state.release_requires.items()},
                "advisories": state.advisories,
                "yanks": list(state.yanks),
                "freezes": state.freezes,
                "scans": state.scans,
                "acceptances": state.acceptances,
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
                state.releases = set()
                for r in body.get("releases", []):
                    if len(r) >= 3: state.releases.add((r[0], r[1], r[2]))
                    elif len(r) == 2: state.releases.add(("plain", r[0], r[1]))
                state.release_days = {}
                for k, v in body.get("release_days", {}).items():
                    parts = k.split(':')
                    if len(parts) >= 3: state.release_days[(parts[0], parts[1], parts[2])] = v
                    elif len(parts) == 2: state.release_days[("plain", parts[0], parts[1])] = v
                state.release_requires = {}
                for k, reqs in body.get("release_requires", {}).items():
                    parts = k.split(':')
                    if len(parts) >= 3: state.release_requires[(parts[0], parts[1], parts[2])] = reqs
                state.advisories = body.get("advisories", {})
                state.yanks = set()
                for y in body.get("yanks", []):
                    if len(y) >= 3: state.yanks.add((y[0], y[1], y[2]))
                    elif len(y) == 2: state.yanks.add(("plain", y[0], y[1]))
                state.freezes = body.get("freezes", {})
                state.scans = body.get("scans", {})
                state.acceptances = body.get("acceptances", [])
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
            
            eco = validate_ecosystem(body.get("ecosystem"))
            if eco is None:
                self.send_error_resp(422, "validation_failed", "Invalid ecosystem")
                return
            pkg = body.get("package")
            ver = body.get("version")
            day = body.get("day")
            requires = body.get("requires", [])
            if not validate_package(pkg) or not validate_version(ver) or not isinstance(day, int) or not isinstance(requires, list) or len(requires) > 10:
                self.send_error_resp(422, "validation_failed", "Invalid release parameters")
                return

            req_list = []
            for req in requires:
                if not isinstance(req, dict):
                    self.send_error_resp(422, "validation_failed", "Invalid requirement format")
                    return
                req_pkg = req.get("package")
                rng = req.get("range")
                if not validate_package(req_pkg) or req_pkg == pkg or not isinstance(rng, dict):
                    self.send_error_resp(422, "validation_failed", "Invalid requirement fields")
                    return
                intro = rng.get("introduced")
                fixed = rng.get("fixed")
                if intro is not None and not validate_version(intro):
                    self.send_error_resp(422, "validation_failed", "Invalid introduced version")
                    return
                if fixed is not None and not validate_version(fixed):
                    self.send_error_resp(422, "validation_failed", "Invalid fixed version")
                    return
                req_list.append({"package": req_pkg, "range": {"introduced": intro, "fixed": fixed}})

            key = (eco, pkg, ver)
            if key in state.releases:
                self.send_error_resp(409, "already_released", "Version already released")
                return

            state.releases.add(key)
            state.release_days[key] = day
            state.release_requires[key] = req_list
            state.save()
            resp = {}
            self.store_idempotency("feed", body, 201, resp)
            self.send_json(201, resp)
            return

        # POST /yanks
        if method == "POST" and path == "/yanks":
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            eco = validate_ecosystem(body.get("ecosystem"))
            if eco is None:
                self.send_error_resp(422, "validation_failed", "Invalid ecosystem")
                return
            pkg = body.get("package")
            ver = body.get("version")
            day = body.get("day")
            if not validate_package(pkg) or not validate_version(ver) or not isinstance(day, int):
                self.send_error_resp(422, "validation_failed", "Invalid yank parameters")
                return

            key = (eco, pkg, ver)
            if key not in state.releases:
                self.send_error_resp(409, "unknown_release", "Unknown release")
                return
            if key in state.yanks:
                self.send_error_resp(409, "already_yanked", "Already yanked")
                return

            state.yanks.add(key)
            state.save()
            resp = {"yank": {"ecosystem": eco, "package": pkg, "version": ver, "day": day}}
            self.store_idempotency("feed", body, 200, resp)
            self.send_json(200, resp)
            return

        # POST /freezes
        if method == "POST" and path == "/freezes":
            dep_id = body.get("deployment_id")
            from_day = body.get("from")
            until_day = body.get("until")
            day = body.get("day")

            if not validate_id(dep_id) or not isinstance(from_day, int) or not isinstance(until_day, int) or not isinstance(day, int):
                self.send_error_resp(422, "validation_failed", "Invalid freeze parameters")
                return

            if dep_id not in state.deployments:
                self.send_error_resp(404, "not_found", "Deployment not found")
                return

            dep = state.deployments[dep_id]
            if not self.authenticate("team", team_id=dep["team_id"]):
                return

            err = self.check_day_and_idempotency(body, "team" if dep["team_id"] in state.teams else "ops")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            if dep_id not in state.freezes:
                state.freezes[dep_id] = []
            
            freeze_obj = {"deployment_id": dep_id, "from": from_day, "until": until_day, "day": day}
            state.freezes[dep_id].append({"from": from_day, "until": until_day})
            state.save()
            resp = {"freeze": freeze_obj}
            caller = "team" if dep["team_id"] in state.teams else "ops"
            self.store_idempotency(caller, body, 201, resp)
            self.send_json(201, resp)
            return

        # POST /acceptances
        if method == "POST" and path == "/acceptances":
            dep_id = body.get("deployment_id")
            adv_id = body.get("advisory_id")
            from_day = body.get("day")
            until_day = body.get("until")

            if not validate_id(dep_id) or not validate_id(adv_id) or not isinstance(from_day, int) or not isinstance(until_day, int):
                self.send_error_resp(422, "validation_failed", "Invalid acceptance parameters")
                return

            if dep_id not in state.deployments:
                self.send_error_resp(404, "not_found", "Deployment not found")
                return

            dep = state.deployments[dep_id]
            if not self.authenticate("team", team_id=dep["team_id"]):
                return

            err = self.check_day_and_idempotency(body, "team" if dep["team_id"] in state.teams else "ops")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            if adv_id not in state.advisories:
                self.send_error_resp(409, "not_exposed", "Advisory not exposed or unknown")
                return

            acceptance_obj = {"deployment_id": dep_id, "advisory_id": adv_id, "from": from_day, "until": until_day}
            state.acceptances.append(acceptance_obj)
            state.save()
            resp = {"acceptance": acceptance_obj}
            caller = "team" if dep["team_id"] in state.teams else "ops"
            self.store_idempotency(caller, body, 201, resp)
            self.send_json(201, resp)
            return

        # POST /advisories
        if method == "POST" and path == "/advisories":
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            eco = validate_ecosystem(body.get("ecosystem"))
            if eco is None:
                self.send_error_resp(422, "validation_failed", "Invalid ecosystem")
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
                "ecosystem": eco,
                "package": pkg,
                "ranges": ranges,
                "severity": severity,
                "likelihood": likelihood,
                "published_day": day,
                "exploited_day": None,
                "amended_day": None,
                "withdrawn_day": None,
                "amendments": []
            }
            state.save()
            resp = {}
            self.store_idempotency("feed", body, 201, resp)
            self.send_json(201, resp)
            return

        # POST /advisories/{id}/amendments
        m_amend = re.match(r"^/advisories/([^/]+)/amendments$", path)
        if method == "POST" and m_amend:
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            adv_id = m_amend.group(1)
            day = body.get("day")
            ranges = body.get("ranges")
            severity = body.get("severity")

            if adv_id not in state.advisories or not isinstance(day, int) or (ranges is None and severity is None):
                self.send_error_resp(422, "validation_failed", "Invalid amendment parameters")
                return

            adv = state.advisories[adv_id]
            if adv.get("withdrawn_day") is not None:
                self.send_error_resp(409, "withdrawn", "Advisory is withdrawn")
                return

            if ranges is not None:
                adv["ranges"] = ranges
            if severity is not None:
                adv["severity"] = severity
            adv["amended_day"] = day
            state.save()
            resp = {"advisory": adv}
            self.store_idempotency("feed", body, 200, resp)
            self.send_json(200, resp)
            return

        # POST /advisories/{id}/withdrawal
        m_withdraw = re.match(r"^/advisories/([^/]+)/withdrawal$", path)
        if method == "POST" and m_withdraw:
            if not self.authenticate("feed"):
                return
            err = self.check_day_and_idempotency(body, "feed")
            if err:
                self.send_error_resp(err[0], err[1], err[2])
                return

            adv_id = m_withdraw.group(1)
            day = body.get("day")

            if adv_id not in state.advisories or not isinstance(day, int):
                self.send_error_resp(422, "validation_failed", "Invalid withdrawal parameters")
                return

            adv = state.advisories[adv_id]
            if adv.get("withdrawn_day") is not None:
                self.send_error_resp(409, "withdrawn", "Advisory is already withdrawn")
                return

            adv["withdrawn_day"] = day
            state.save()
            resp = {"advisory": adv}
            self.store_idempotency("feed", body, 200, resp)
            self.send_json(200, resp)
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
            since = body.get("since")
            if adv_id not in state.advisories or not isinstance(day, int):
                self.send_error_resp(404, "not_found", "Advisory not found or invalid day")
                return

            adv = state.advisories[adv_id]
            if adv.get("withdrawn_day") is not None:
                self.send_error_resp(409, "withdrawn", "Advisory is withdrawn")
                return
            if adv["exploited_day"] is not None:
                self.send_error_resp(409, "already_exploited", "Already flagged as exploited")
                return

            exploited_val = day
            if since is not None:
                if not isinstance(since, int) or not (0 <= since <= day):
                    self.send_error_resp(422, "validation_failed", "Invalid since parameter")
                    return
                if since < adv["published_day"]:
                    self.send_error_resp(409, "before_publication", "Exploit since before publication")
                    return
                exploited_val = since

            adv["exploited_day"] = exploited_val
            state.save()
            resp = {"advisory": adv}
            self.store_idempotency("feed", body, 200, resp)
            self.send_json(200, resp)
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
            self.send_json(200, {"advisory": state.advisories[adv_id]})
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

            if day < state.highest_day - 14:
                self.send_error_resp(409, "stale_time", "Scan day too old")
                return

            pkg_map = {}
            for p_entry in pkgs:
                eco = validate_ecosystem(p_entry.get("ecosystem"))
                if eco is None:
                    self.send_error_resp(422, "validation_failed", "Invalid ecosystem")
                    return
                pkg_name = p_entry.get("package")
                ver = p_entry.get("version")
                if not validate_package(pkg_name) or not validate_version(ver):
                    self.send_error_resp(422, "validation_failed", "Invalid package or version in scan")
                    return
                if (eco, pkg_name, ver) not in state.releases:
                    self.send_error_resp(409, "unknown_release", f"Unknown release {eco}:{pkg_name} {ver}")
                    return
                pkg_map[(eco, pkg_name)] = ver

            if dep_id not in state.scans:
                state.scans[dep_id] = []
            state.scans[dep_id].append({"day": day, "packages": pkg_map})
            state.save()
            resp = {}
            self.store_idempotency("scanner", body, 200, resp)
            self.send_json(200, resp)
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
            
            as_of_param = query_params.get("as_of")
            as_of_day = None
            if as_of_param:
                try:
                    as_of_day = int(as_of_param[0])
                    if not (0 <= as_of_day <= state.highest_day):
                        self.send_error_resp(422, "validation_failed", "Invalid as_of day range")
                        return
                except ValueError:
                    self.send_error_resp(422, "validation_failed", "Invalid as_of parameter")
                    return

            scan_day = None
            scan_pkgs = {}
            deploy_scans = state.scans.get(dep_id, [])
            valid_scans = [s for s in deploy_scans if as_of_day is None or s["day"] <= as_of_day]
            if valid_scans:
                latest_scan = max(valid_scans, key=lambda s: s["day"])
                scan_day = latest_scan["day"]
                scan_pkgs = latest_scan["packages"]

            formatted_scan_pkgs = [{"ecosystem": eco, "package": pkg, "version": ver} for (eco, pkg), ver in scan_pkgs.items()]
            self.send_json(200, {
                "deployment_id": dep_id,
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": dep["windows"],
                "scan": {"day": scan_day, "packages": formatted_scan_pkgs} if scan_day is not None else None,
                "last_scan_day": scan_day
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
            resp = {}
            self.store_idempotency("ops", body, 200, resp)
            self.send_json(200, resp)
            return

        # GET /exposures
        if method == "GET" and path == "/exposures":
            if not self.authenticate("ops"):
                return
            as_of_param = query_params.get("as_of")
            known_param = query_params.get("known")
            as_of_day = None
            known_day = None

            if as_of_param:
                try:
                    as_of_day = int(as_of_param[0])
                    if not (0 <= as_of_day <= state.highest_day):
                        self.send_error_resp(422, "validation_failed", "Invalid as_of day range")
                        return
                except ValueError:
                    self.send_error_resp(422, "validation_failed", "Invalid as_of parameter")
                    return

            if known_param:
                if as_of_day is None:
                    self.send_error_resp(422, "validation_failed", "known requires as_of")
                    return
                try:
                    known_day = int(known_param[0])
                    if not (as_of_day <= known_day <= state.highest_day):
                        self.send_error_resp(422, "validation_failed", "Invalid known day range")
                        return
                except ValueError:
                    self.send_error_resp(422, "validation_failed", "Invalid known parameter")
                    return

            exposures = []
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

            upgrades = []
            plan = {
                "day": day,
                "slots": slots,
                "upgrades": upgrades
            }
            state.plans[day] = plan
            state.save()
            resp = plan
            self.store_idempotency("ops", body, 201, resp)
            self.send_json(201, resp)
            return

        # GET /dashboard
        if method == "GET" and path == "/dashboard":
            html = """<!DOCTYPE html>
<html>
<head><title>Dashboard</title></head>
<body>
<h1>Exposure Dashboard</h1>
<div>
  <input type="text" data-testid="dashboard-token" id="token" placeholder="Ops Token">
  <button data-testid="dashboard-open" id="open">Open</button>
  <button data-testid="dashboard-refresh" id="refresh">Refresh</button>
</div>
<div data-testid="dashboard-error" id="error" style="display:none; color:red;"></div>
<div id="fleet" style="display:none;">
  <div>Day: <span data-testid="summary-day">0</span></div>
  <div>Open Exposures: <span data-testid="summary-open-exposures">0</span></div>
  <div>Overdue: <span data-testid="summary-overdue">0</span></div>
  <div>Exploited Open: <span data-testid="summary-exploited-open">0</span></div>
  <div>Risk: <span data-testid="summary-risk">0</span></div>
  <select data-testid="exposures-ecosystem" id="ecosystem">
    <option value="">All</option>
    <option value="plain">plain</option>
    <option value="wren">wren</option>
    <option value="heron">heron</option>
    <option value="crane">crane</option>
  </select>
  <div data-testid="exposures" id="exposures-container"></div>
</div>
<script>
async function loadFleet() {
  const token = document.getElementById('token').value;
  const errEl = document.getElementById('dashboard-error');
  const fleetEl = document.getElementById('fleet');
  try {
    const res = await fetch('/summary', {headers: {'Authorization': 'Bearer ' + token}});
    if (!res.ok) {
      errEl.textContent = 'Invalid token';
      errEl.style.display = 'block';
      fleetEl.style.display = 'none';
      return;
    }
    const data = await res.json();
    errEl.style.display = 'none';
    fleetEl.style.display = 'block';
    document.querySelector('[data-testid="summary-day"]').textContent = data.day || 0;
    document.querySelector('[data-testid="summary-open-exposures"]').textContent = data.open_exposures || 0;
    document.querySelector('[data-testid="summary-overdue"]').textContent = data.overdue || 0;
    document.querySelector('[data-testid="summary-exploited-open"]').textContent = data.exploited_open || 0;
    document.querySelector('[data-testid="summary-risk"]').textContent = data.risk || 0;
  } catch (e) {
    errEl.textContent = 'Error loading fleet';
    errEl.style.display = 'block';
  }
}
document.getElementById('open').onclick = loadFleet;
document.getElementById('refresh').onclick = loadFleet;
</script>
</body>
</html>
"""
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # GET /summary
        if method == "GET" and path == "/summary":
            if not self.authenticate("ops"):
                return
            as_of_param = query_params.get("as_of")
            known_param = query_params.get("known")
            as_of_day = None
            known_day = None

            if as_of_param:
                try:
                    as_of_day = int(as_of_param[0])
                    if not (0 <= as_of_day <= state.highest_day):
                        self.send_error_resp(422, "validation_failed", "Invalid as_of day range")
                        return
                except ValueError:
                    self.send_error_resp(422, "validation_failed", "Invalid as_of parameter")
                    return

            if known_param:
                if as_of_day is None:
                    self.send_error_resp(422, "validation_failed", "known requires as_of")
                    return
                try:
                    known_day = int(known_param[0])
                    if not (as_of_day <= known_day <= state.highest_day):
                        self.send_error_resp(422, "validation_failed", "Invalid known day range")
                        return
                except ValueError:
                    self.send_error_resp(422, "validation_failed", "Invalid known parameter")
                    return

            summary_day = as_of_day if as_of_day is not None else state.highest_day
            self.send_json(200, {
                "day": summary_day,
                "open_exposures": 0,
                "overdue": 0,
                "exploited_open": 0,
                "risk": 0
            })
            return

        self.send_error_resp(404, "not_found", "Not found")

def run(server_class=HTTPServer, handler_class=ExposureHandler, port=8080):
    server_address = ('', port)
    httpd_obj = server_class(('127.0.0.1', port), handler_class)
    httpd_obj.serve_forever()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    run(port=port)
