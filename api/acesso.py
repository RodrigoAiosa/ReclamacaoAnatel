"""Função serverless (Vercel, Python): POST /api/acesso

Registra uma linha por visita em telemetria_reclamacaoanatel.csv (neste repositório, via API do GitHub).
Localização: se o visitante autorizar o navegador (GPS/Wi-Fi), vêm estado, cidade e bairro reais (fonte_local=gps) e
coordenadas arredondadas a ~1 km. Sem autorização, usa o estado/cidade estimados pelo IP (cabeçalhos x-vercel-ip-*, fonte_local=ip).
O endereço IP NÃO é gravado.

Variáveis de ambiente (Vercel):
  GH_TELEMETRIA_TOKEN  token do GitHub com permissão de escrita em "Contents" deste repositório (obrigatória)
  GH_TELEMETRIA_REPO   padrão: RodrigoAiosa/ReclamacaoAnatel
  GH_TELEMETRIA_BRANCH padrão: main
O commit leva "[skip ci]" na mensagem para a Vercel não republicar o site a cada visita.
"""
from http.server import BaseHTTPRequestHandler
from datetime import datetime, timezone, timedelta
from urllib.parse import unquote, urlparse
from urllib import request as rq, error as er
import base64, csv, io, json, os, random, re, time

ARQ = "telemetria_reclamacaoanatel.csv"
COLS = ["data_hora_brasilia", "pagina", "visitante_id", "pais", "estado", "cidade",
        "dispositivo", "navegador", "origem", "idioma", "tela",
        "fonte_local", "bairro", "lat_aprox", "lon_aprox",
        "visita_id", "parte", "tipo_visitante", "n_visitas", "duracao_s", "tempo_ativo_s", "telas_visitadas", "tempo_por_tela_s",
        "filtros_usados", "n_cliques", "rolagem_max_pct", "carga_ms", "janela", "conexao", "fuso", "utm", "erros_js"]
BRT = timezone(timedelta(hours=-3))
BOT = re.compile(r"bot|crawl|spider|slurp|preview|headless|lighthouse|monitor|uptime|curl|python-requests"
                 r"|linkedinbot|apache-httpclient|facebookexternalhit|whatsapp|telegrambot|slackbot|twitterbot", re.I)
# Os robôs de prévia/verificação do LinkedIn (Microsoft) abrem a página com Chrome "normal" (UA comum, executam JS) a partir de
# datacenters dos EUA (ex.: Boydton/VA = Azure), então o User-Agent não os denuncia: filtramos pela cidade do datacenter.
# Ajustável sem deploy de código: variável de ambiente IGNORAR_CIDADES_DC (separada por vírgula).
DC_CIDADES = {c.strip().lower() for c in os.environ.get(
    "IGNORAR_CIDADES_DC", "Boydton,Ashburn,Council Bluffs,The Dalles,Quincy,Moses Lake").split(",") if c.strip()}


def _datacenter(h):
    return (unquote(h.get("x-vercel-ip-country") or "").upper() == "US"
            and unquote(h.get("x-vercel-ip-city") or "").strip().lower() in DC_CIDADES)


LINKEDIN_APP =re.compile(r"LinkedInApp|\[LinkedIn", re.I)   # navegador interno do app do LinkedIn: visita humana, não descartar


def _limpa(v, n=80):
    v = re.sub(r"[\r\n\t]+", " ", str(v or "")).strip()[:n]
    return "'" + v if v and v[0] in "=+-@" else v          # evita injeção de fórmula ao abrir no Excel


def _navegador(ua):
    for nome, pad in (("Edge", r"Edg/"), ("Opera", r"OPR/"), ("Chrome", r"Chrome/"),
                      ("Firefox", r"Firefox/"), ("Safari", r"Safari/")):
        if re.search(pad, ua):
            return nome
    return "Outro"


def _dispositivo(ua):
    return "mobile" if re.search(r"Mobi|Android|iPhone", ua) else "tablet" if re.search(r"iPad|Tablet", ua) else "desktop"


def _coord(v, lim):
    try:
        x = float(v)
        return round(x, 2) if -lim <= x <= lim else None   # 2 casas decimais ≈ 1 km: precisão de bairro, sem expor endereço
    except (TypeError, ValueError):
        return None


def _int(v, mx):
    try:
        return max(0, min(int(float(v)), mx))
    except (TypeError, ValueError):
        return ""


def _linha(h, corpo):
    ua = h.get("user-agent", "")
    ref = urlparse(corpo.get("ref") or "").netloc
    if not ref and LINKEDIN_APP.search(ua):
        ref = "linkedin_app"                      # o app do LinkedIn costuma abrir o link sem Referer
    pag = corpo.get("pagina")
    estado = _limpa(unquote(h.get("x-vercel-ip-country-region") or ""), 3) or "N/I"
    cidade = _limpa(unquote(h.get("x-vercel-ip-city") or ""), 60) or "N/I"
    pais, fonte, bairro, lat, lon = _limpa(h.get("x-vercel-ip-country"), 2), "ip", "", "", ""
    la, lo = _coord(corpo.get("lat"), 90), _coord(corpo.get("lon"), 180)
    if corpo.get("fonte") == "gps" and la is not None and lo is not None:
        uf = _limpa(corpo.get("uf"), 2).upper()
        if re.fullmatch(r"[A-Z]{2}", uf) and _limpa(corpo.get("cidade"), 60):
            fonte, estado, cidade = "gps", uf, _limpa(corpo.get("cidade"), 60)
            bairro, lat, lon, pais = _limpa(corpo.get("bairro"), 60), la, lo, "BR"
    return [datetime.now(BRT).strftime("%Y-%m-%d %H:%M:%S"),
            "/m" if pag == "/m" else "/",
            _limpa(corpo.get("vid"), 36), pais, estado, cidade,
            _dispositivo(ua), _navegador(ua),
            _limpa(ref or "direto", 60), _limpa(corpo.get("lang"), 10), _limpa(corpo.get("tela"), 12),
            fonte, bairro, lat, lon,
            _limpa(corpo.get("pid"), 12), _int(corpo.get("seq"), 99),
            "recorrente" if (_int(corpo.get("nv"), 10**6) or 1) > 1 else "nova", _int(corpo.get("nv"), 10**6),
            _int(corpo.get("dur"), 86400), _int(corpo.get("ativo"), 86400),
            _limpa(corpo.get("telas"), 300), _limpa(corpo.get("tempos"), 300), _limpa(corpo.get("filtros"), 300),
            _int(corpo.get("cliques"), 100000), _int(corpo.get("rolou"), 100), _int(corpo.get("carga"), 600000),
            _limpa(corpo.get("vp"), 12), _limpa(corpo.get("net"), 10), _limpa(corpo.get("tz"), 40),
            _limpa(corpo.get("utm"), 80), _int(corpo.get("erros"), 1000)]


def _gh(url, tok, metodo="GET", dados=None):
    req = rq.Request(url, method=metodo, data=json.dumps(dados).encode() if dados else None, headers={
        "Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
        "User-Agent": "reclamacaoanatel-telemetria", "X-GitHub-Api-Version": "2022-11-28"})
    with rq.urlopen(req, timeout=6) as r:
        return json.loads(r.read())


def gravar(linha):
    tok = os.environ.get("GH_TELEMETRIA_TOKEN")
    if not tok:
        raise RuntimeError("GH_TELEMETRIA_TOKEN ausente")
    repo = os.environ.get("GH_TELEMETRIA_REPO", "RodrigoAiosa/ReclamacaoAnatel")
    br = os.environ.get("GH_TELEMETRIA_BRANCH", "main")
    url = f"https://api.github.com/repos/{repo}/contents/{ARQ}"
    for tentativa in range(4):                        # visitas simultâneas disputam o mesmo arquivo: refaz com o sha novo
        try:
            atual = _gh(f"{url}?ref={br}", tok)
            texto = base64.b64decode(atual["content"]).decode("utf-8")
            sha = atual["sha"]
        except er.HTTPError as e:
            if e.code != 404:
                raise
            texto, sha = ",".join(COLS) + "\n", None
        if texto and not texto.endswith("\n"):
            texto += "\n"
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerow(linha)
        dados = {"message": "telemetria: nova visita [skip ci]", "branch": br,
                 "content": base64.b64encode((texto + buf.getvalue()).encode("utf-8")).decode()}
        if sha:
            dados["sha"] = sha
        try:
            _gh(url, tok, "PUT", dados)
            return True
        except er.HTTPError as e:
            if e.code not in (409, 422) or tentativa == 3:
                raise
            time.sleep(random.uniform(.2, .8))
    return False


class handler(BaseHTTPRequestHandler):
    def _resp(self, code):
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_POST(self):
        try:
            n = min(int(self.headers.get("content-length") or 0), 6000)
            corpo = json.loads(self.rfile.read(n) or b"{}")
            if BOT.search(self.headers.get("user-agent", "")):
                return self._resp(204)
            h = {k.lower(): v for k, v in self.headers.items()}
            if _datacenter(h):                          # robô de prévia (LinkedIn/Azure etc.): não conta como visita
                return self._resp(204)
            gravar(_linha(h, corpo))
            self._resp(204)
        except Exception as e:                          # telemetria nunca pode quebrar o dashboard
            det = ""
            if isinstance(e, er.HTTPError):
                try:
                    det = e.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
            print("telemetria falhou:", repr(e), det)
            self._resp(204)

    do_GET = lambda self: self._resp(405)
