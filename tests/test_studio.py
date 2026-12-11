"""Fase 9b: Synapse Studio (web interface, team login, roles, journey, audit, AI questions)."""

import json
from pathlib import Path

import pytest

from scripts.synapse_lib.llm_gateway import LlmResponse
from scripts.synapse_lib.studio import page
from scripts.synapse_lib.studio.app import StudioApp, load_policy
from scripts.synapse_lib.studio.assistant import StudioAssistant
from scripts.synapse_lib.studio.auth import AuthError, SessionManager, UserStore, verify_password
from scripts.synapse_lib.studio.jobs import JobRunner, redact
from scripts.synapse_lib.studio.server import check_binding

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT)
PASSWORD = "senha-de-teste-123"


class FakeAdapter:
    provider = "anthropic"

    def __init__(self):
        self.prompts = []

    def complete(self, prompt, model, max_tokens, effort):
        self.prompts.append(prompt)
        return LlmResponse(text="Proximo passo: QA de dados.", model=model, usage={"input_tokens": 50, "output_tokens": 8})


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def studio(tmp_path):
    policy = json.loads(json.dumps(POLICY))
    policy["users"]["iterations"] = 1000  # fast hashing in tests only
    store = UserStore(tmp_path / "users.json", policy)
    store.add("ana", "Ana Viewer", "viewer", PASSWORD)
    store.add("op", "Otto Operador", "operator", PASSWORD)
    store.add("apr", "Paula Aprovadora", "approver", PASSWORD)
    store.add("maicon", "Maicon Adone", "admin", PASSWORD)
    clock = Clock()
    calls = []

    def runner(argv, cwd, timeout):
        calls.append((argv, cwd))
        return 0, "ok password=abc123"

    projects = tmp_path / "projetos"
    project = projects / "cliente_x"
    (project / "config").mkdir(parents=True)
    (project / "config" / "project_universe.json").write_text(
        json.dumps({"universe": "custom", "universe_label": "Composto", "modules": ["data_engineering", "analytics"]}), encoding="utf-8"
    )
    (project / "config" / "cicd_policy.json").write_text(json.dumps({"approvers": {"prod": ["Maicon Adone"]}}), encoding="utf-8")
    (project / "config" / "business_solution_analysis.json").write_text(json.dumps({"status": "analyzed"}), encoding="utf-8")
    adapter = FakeAdapter()
    app = StudioApp(
        tmp_path,
        policy=policy,
        sessions=SessionManager(store, policy, clock=clock),
        jobs=JobRunner(tmp_path, policy, runner=runner, synchronous=True),
        assistant=StudioAssistant(ROOT, policy, adapters={"anthropic": adapter}),
        projects_root=projects,
    )
    return {"app": app, "calls": calls, "clock": clock, "store": store, "adapter": adapter, "tmp": tmp_path, "project": project}


def login(app, username):
    response = app.handle("POST", "/api/login", {"Content-Type": "application/json"}, json.dumps({"username": username, "password": PASSWORD}).encode())
    assert response.status == 200, response.body
    cookie = response.headers["Set-Cookie"]
    me = json.loads(response.body)
    return {"Cookie": cookie.split(";")[0], "X-CSRF-Token": me["csrf"], "Content-Type": "application/json"}, me, cookie


def post(app, path, headers, payload):
    response = app.handle("POST", path, headers, json.dumps(payload).encode())
    return response.status, json.loads(response.body)


def test_accounts_keep_only_salted_hashes_and_validate_input(studio):
    raw = (studio["tmp"] / "users.json").read_text(encoding="utf-8")
    assert PASSWORD not in raw
    user = studio["store"].get("maicon")
    assert verify_password(PASSWORD, user) and not verify_password("outra-senha-qualquer", user)
    with pytest.raises(AuthError):
        studio["store"].add("curto", "Curto", "viewer", "123")
    with pytest.raises(AuthError):
        studio["store"].add("x y", "Nome", "viewer", PASSWORD)
    with pytest.raises(AuthError):
        studio["store"].add("novo", "Nome", "root", PASSWORD)
    assert "hash" not in studio["store"].list()[0]


def test_login_cookie_is_http_only_and_failures_lock_the_account(studio):
    app = studio["app"]
    _, me, cookie = login(app, "ana")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and me["role"] == "viewer"
    for _ in range(POLICY["server"]["max_login_attempts"]):
        bad = app.handle("POST", "/api/login", {"Content-Type": "application/json"}, json.dumps({"username": "op", "password": "errada-errada"}).encode())
        assert bad.status == 401
    locked = app.handle("POST", "/api/login", {"Content-Type": "application/json"}, json.dumps({"username": "op", "password": PASSWORD}).encode())
    assert locked.status == 401 and b"too many" in locked.body
    studio["clock"].now += POLICY["server"]["lockout_minutes"] * 60 + 1
    login(app, "op")


def test_sessions_expire_and_disabled_users_lose_access(studio):
    app = studio["app"]
    headers, _, _ = login(app, "op")
    assert app.handle("GET", "/api/me", headers).status == 200
    studio["store"].set_disabled("op", True)
    assert app.handle("GET", "/api/me", headers).status == 401
    headers, _, _ = login(app, "ana")
    studio["clock"].now += POLICY["server"]["session_ttl_minutes"] * 60 + 1
    assert app.handle("GET", "/api/me", headers).status == 401


def test_api_requires_login_and_csrf(studio):
    app = studio["app"]
    assert app.handle("GET", "/api/projects", {}).status == 401
    headers, _, _ = login(app, "op")
    no_csrf = {key: value for key, value in headers.items() if key != "X-CSRF-Token"}
    status, _ = post(app, "/api/projects/cliente_x/actions/ci", no_csrf, {})
    assert status == 403
    assert studio["calls"] == []


def test_journey_follows_the_contracted_modules(studio):
    app = studio["app"]
    headers, _, _ = login(app, "ana")
    projects = json.loads(app.handle("GET", "/api/projects", headers).body)["projects"]
    assert projects == [{"name": "cliente_x", "universe": "custom", "label": "Composto", "modules": ["data_engineering", "analytics"]}]
    state = json.loads(app.handle("GET", "/api/projects/cliente_x", headers).body)
    status = {stage["id"]: stage["status"] for stage in state["stages"]}
    assert status["briefing"] == "done" and status["data_engineering"] == "pending" and status["analytics"] == "pending"
    assert status["ml"] == status["ai"] == status["chatbot"] == "not_contracted"
    assert state["next_stage"] == "data_quality"
    (studio["project"] / "artifacts" / "analytics").mkdir(parents=True)
    (studio["project"] / "artifacts" / "analytics" / ".gitkeep").write_text("", encoding="utf-8")
    (studio["project"] / "artifacts" / "data_engineering").mkdir(parents=True)
    (studio["project"] / "artifacts" / "data_engineering" / "runs.jsonl").write_text("{}\n", encoding="utf-8")
    state = json.loads(app.handle("GET", "/api/projects/cliente_x", headers).body)
    status = {stage["id"]: stage["status"] for stage in state["stages"]}
    assert status["data_engineering"] == "done" and status["analytics"] == "pending"
    assert app.handle("GET", "/api/projects/..%2Fetc", headers).status == 404


def test_roles_gate_actions_and_denials_are_audited(studio):
    app = studio["app"]
    headers, _, _ = login(app, "ana")
    status, body = post(app, "/api/projects/cliente_x/actions/ci", headers, {})
    assert status == 403 and "viewer" in body["error"]
    headers, _, _ = login(app, "op")
    status, job = post(app, "/api/projects/cliente_x/actions/ci", headers, {})
    assert status == 202 and job["status"] == "succeeded"
    argv, cwd = studio["calls"][-1]
    assert argv[1:] == ["scripts/synapse_ci.py", "ci", "--no-build"] and cwd == studio["project"]
    assert "abc123" not in job["output"]  # secrets redacted from job output
    status, _ = post(app, "/api/projects/cliente_x/actions/qa_plan_approve", headers, {})
    assert status == 403
    events = [event["event"] for event in JobRunner(studio["tmp"], POLICY).audit_tail()]
    assert "denied" in events and "action_finished" in events


def test_parameters_are_validated_and_never_reach_a_shell(studio):
    app = studio["app"]
    headers, _, _ = login(app, "op")
    status, body = post(app, "/api/projects/cliente_x/actions/data_quality", headers, {"params": {"source": "erp; del *"}})
    assert status == 400 and "invalid source" in body["error"]
    status, body = post(app, "/api/projects/cliente_x/actions/data_quality", headers, {"params": {}})
    assert status == 400 and "missing parameter" in body["error"]
    status, _ = post(app, "/api/projects/cliente_x/actions/data_quality", headers, {"params": {"source": "erp_vendas", "project": "outro"}})
    assert status == 202
    argv, _ = studio["calls"][-1]
    assert argv[-2:] == ["--source", "erp_vendas"]
    status, _ = post(app, "/api/projects/cliente_x/actions/rm_rf", headers, {})
    assert status == 404


def test_approvals_sign_with_the_logged_user_and_prod_needs_named_approver(studio):
    app = studio["app"]
    headers, _, _ = login(app, "apr")
    status, _ = post(app, "/api/projects/cliente_x/actions/qa_plan_approve", headers, {"params": {"approver": "Maicon Adone"}})
    assert status == 202
    assert studio["calls"][-1][0][-2:] == ["--approver", "Paula Aprovadora"]
    status, body = post(app, "/api/projects/cliente_x/actions/promote_prod", headers, {})
    assert status == 400 and "named approver" in body["error"]
    headers, _, _ = login(app, "maicon")
    status, _ = post(app, "/api/projects/cliente_x/actions/promote_prod", headers, {})
    assert status == 202 and studio["calls"][-1][0][-4:] == ["--env", "prod", "--approver", "Maicon Adone"]


def test_create_project_needs_full_briefing_and_passes_modules_to_the_factory(studio):
    app = studio["app"]
    headers, _, _ = login(app, "op")
    status, body = post(app, "/api/projects", headers, {"name": "novo", "goal": "x", "modules": ["analytics"]})
    assert status == 400 and "briefing incompleto" in body["error"]
    briefing = {"name": "novo_cliente", "goal": "Painel", "problem": "Vendas caem", "metric": "KPI reconciliado", "sources": "ERP", "risk": "medio"}
    status, job = post(app, "/api/projects", headers, {**briefing, "modules": ["chatbot", "Engenharia de Dados"]})
    assert status == 202 and job["action"] == "create_project"
    argv, cwd = studio["calls"][-1]
    assert argv[0] == "powershell" and argv[argv.index("-Modulos") + 1] == "data_engineering,chatbot"
    assert argv[argv.index("-NomeProjeto") + 1] == "novo_cliente" and cwd == studio["tmp"]
    status, _ = post(app, "/api/projects", headers, {**briefing, "name": "cliente_x", "universe": "completo"})
    assert status == 400  # already exists
    viewer, _, _ = login(app, "ana")
    status, _ = post(app, "/api/projects", viewer, {**briefing, "name": "outro", "universe": "completo"})
    assert status == 403


def test_ask_goes_through_the_gateway_with_the_journey_as_context(studio):
    app = studio["app"]
    headers, _, _ = login(app, "ana")
    status, answer = post(app, "/api/projects/cliente_x/ask", headers, {"question": "Qual o proximo passo?"})
    assert status == 200 and answer["status"] == "answered" and "QA de dados" in answer["text"]
    prompt = json.dumps(studio["adapter"].prompts[-1], ensure_ascii=False)
    assert "cliente_x" in prompt and "Engenharia de Dados" in prompt
    status, answer = post(app, "/api/ask", headers, {"question": ""})
    assert answer["status"] == "invalid"
    unavailable = StudioAssistant(ROOT, POLICY)
    unavailable._gateway = lambda: (_ for _ in ()).throw(ImportError("anthropic"))  # type: ignore[method-assign]
    assert unavailable.ask("oi")["status"] == "unavailable"


def test_page_assets_have_security_headers_and_no_html_injection(studio):
    response = studio["app"].handle("GET", "/", {})
    assert response.status == 200 and "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert "innerHTML" not in page.JS and "eval(" not in page.JS and "<script>" not in page.INDEX
    assert "http://" not in page.INDEX and "https://" not in page.INDEX  # no CDN


def test_network_binding_requires_tls_and_secrets_are_redacted():
    check_binding("127.0.0.1", tls=False, policy=POLICY)
    check_binding("0.0.0.0", tls=True, policy=POLICY)
    with pytest.raises(ValueError):
        check_binding("0.0.0.0", tls=False, policy=POLICY)
    assert redact("token: abc senha=123 ok") == "token: *** senha=*** ok"


def test_studio_users_never_reach_git_or_generated_projects():
    factory = (ROOT / "scripts" / "create_ai_project.ps1").read_text(encoding="utf-8-sig")
    for name in ('"studio_users.json"', '"data_sources.json"', '"data_targets.json"', '"data_models"'):
        assert name in factory
    assert POLICY["users"]["kept_out_of_git"] is True


def test_overview_and_runs_feed_the_navigation_pages(studio):
    app = studio["app"]
    headers, _, _ = login(app, "op")
    assert json.loads(app.handle("GET", "/api/overview", {}).body)["error"] == "login required"
    post(app, "/api/projects/cliente_x/actions/ci", headers, {"params": {}})
    overview = json.loads(app.handle("GET", "/api/overview", headers).body)
    [project] = overview["projects"]
    assert project["name"] == "cliente_x" and project["stages"]["ml"] == "not_contracted"
    assert [stage["id"] for stage in overview["stages"]][0] == "briefing" and overview["running_jobs"] == 0
    jobs = json.loads(app.handle("GET", "/api/jobs", headers).body)["jobs"]
    assert [job["action"] for job in jobs] == ["ci"] and "output" not in jobs[0]
    for section in ("Engenharia de Dados", "Machine Learning", "Qualidade e entrega", "Administracao"):
        assert section in page.JS


def test_studio_uses_the_synapse_palette_from_the_logo():
    for color in ("#00d4ff", "#0094ff", "#2748ff", "#6c48ff", "#9b39ff"):
        assert color in page.CSS, color
    assert "#ff5f2e" not in page.CSS


def test_studio_shows_the_synapse_logo(studio):
    response = studio["app"].handle("GET", "/static/logo.png", {})
    assert response.status == 200 and response.headers["Content-Type"] == "image/png"
    assert response.body[:8] == b"\x89PNG\r\n\x1a\n"
    assert 'src="/static/logo.png"' in page.INDEX and ">S</span>" not in page.INDEX
