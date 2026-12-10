#!/usr/bin/env python3
"""
Robô do Radar Campinas.

Lê a API pública do SAPL da Câmara Municipal de Campinas
(https://sapl-portal.campinas.sp.leg.br/api/) e gera o arquivo data.json
que o site (index.html) mostra.

Usa só a biblioteca padrão do Python: não precisa instalar nada.
Roda sozinho no GitHub Actions duas vezes por dia (ver .github/workflows).

Uso local:  python3 coletor.py
"""
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

AQUI = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(AQUI, "config.json"), encoding="utf-8"))

BASE = os.environ.get("SAPL_BASE", CONFIG["sapl_base"]).rstrip("/")
API = BASE + "/api"
INICIO = CONFIG["inicio_mandato"]            # "2025-01-01"
ANOS = list(range(int(INICIO[:4]), datetime.now().year + 1))
CACHE_ARQ = os.path.join(AQUI, "cache_autoria.json")
SAIDA = os.path.join(AQUI, "data.json")
BRT = timezone(timedelta(hours=-3))
PAUSA = float(os.environ.get("PAUSA", "0.4"))  # educação com o servidor da Câmara


# ----------------------------------------------------------------- HTTP
def get(url, tentativas=4):
    for t in range(tentativas):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "RadarCampinas/1.0 (transparencia civica)",
                "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                dados = json.loads(r.read().decode("utf-8"))
            time.sleep(PAUSA)
            return dados
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            espera = 3 * (t + 1)
            print(f"  ! erro em {url} ({e}); nova tentativa em {espera}s", file=sys.stderr)
            time.sleep(espera)
    raise RuntimeError(f"Falhou: {url}")


def todas_paginas(caminho, **params):
    """Percorre a paginação do SAPL (formato próprio ou padrão do DRF)."""
    params.setdefault("page_size", 100)
    pagina = 1
    while True:
        params["page"] = pagina
        url = f"{API}/{caminho}/?{urllib.parse.urlencode(params)}"
        d = get(url)
        if isinstance(d, list):
            yield from d
            return
        yield from d.get("results", [])
        pag = d.get("pagination") or {}
        if pag.get("next_page"):
            pagina = int(pag["next_page"])
        elif d.get("next"):
            pagina += 1
        else:
            return


# ------------------------------------------------------------ textos
def sem_acento(s):
    return "".join(c for c in unicodedata.normalize("NFD", s or "")
                   if unicodedata.category(c) != "Mn").lower()


def categoria_do_tipo(desc, sigla):
    d = sem_acento(desc)
    if "ata " in d or d.startswith("ato ") or "protocol" in d or "parecer" in d \
            or "relatorio" in d or "emenda" in d and "organica" not in d \
            or "substitutivo" in d or "recurso" in d or "veto" in d \
            or "processo do tribunal" in d or "oficio" in d:
        return None
    if "indica" in d:
        return "pedido"            # indicação = pedido de serviço no bairro
    if "requerimento" in d:
        return "cobranca"          # requerimento = pedido de informação ao Executivo
    if "mocao" in d or "titulo" in d or "honra" in d or "medalha" in d \
            or "diploma" in d or "voto de" in d or "comenda" in d:
        return "homenagem"
    if "projeto" in d or "proposta de emenda" in d:
        return "lei"
    return None


TEMAS = [
    ("Trânsito", ["transito", "lombada", "redutor de velocidade", "semaforo", "faixa de pedestre",
                  "sinalizacao", "radar", "estacionamento", "rotatoria", "mao unica", "travessia",
                  "ponto de onibus", "onibus", "transporte", "ciclovia", "placa"]),
    ("Asfalto e buracos", ["asfalt", "buraco", "pavimenta", "recape", "tapa-buraco", "tapa buraco",
                           "operacao tapa", "guia e sarjeta", "sarjeta", "cascalh", "via publica"]),
    ("Água e esgoto", ["esgoto", "agua", "sanasa", "galeria", "boca de lobo", "bueiro", "drenagem",
                       "enchente", "alagamento", "vazamento", "corrego"]),
    ("Limpeza e poda", ["poda", "arvore", "limpeza", "rocada", "mato", "capina", "entulho", "lixo",
                        "cata-treco", "cata treco", "varricao", "terreno", "galhos", "coleta"]),
    ("Iluminação", ["ilumina", "lampada", "poste", "luminaria", "led"]),
    ("Praças e lazer", ["praca", "parque", "academia", "playground", "quadra", "campo de futebol",
                        "lazer", "esporte", "calistenia", "pista de caminhada"]),
    ("Saúde", ["saude", "ubs", "centro de saude", "hospital", "medic", "vacina", "dengue",
               "mario gatti", "pronto atendimento", "upa", "consulta", "exame"]),
    ("Educação", ["escola", "creche", "educacao", "ensino", "professor", "cei ", "emef", "naed"]),
    ("Segurança", ["seguranca", "guarda municipal", "policia", "ronda", "camera", "furto", "roubo"]),
    ("Animais", ["animal", "animais", "cachorro", "cao", "gato", "zoonose", "castracao", "pet"]),
    ("Calçadas e acessibilidade", ["calcada", "acessibilidade", "rampa", "cadeirante", "deficiencia"]),
]


def _re_chave(k):
    k = k.strip()
    fim = r"\b" if len(k) <= 4 else ""
    return r"\b" + re.escape(k) + fim


TEMAS_RE = [(nome, re.compile("|".join(_re_chave(k) for k in chaves))) for nome, chaves in TEMAS]


def tema_de(ementa):
    e = sem_acento(ementa)
    for nome, rx in TEMAS_RE:
        if rx.search(e):
            return nome
    return "Outros"


LOGR = r"(?:Rua|R\.|Avenida|Av\.?|Alameda|Al\.|Travessa|Tv\.|Estrada|Rodovia|Rod\.|Praça|Pça\.?|Viela|Largo|Viaduto|Via)"
RE_RUA = re.compile(LOGR + r"\s+((?:d[aoe]s?\s+)?[A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9][^,;:()\n–—-]{2,70}?)"
                    r"(?=\s*(?:,|;|\(|\)|\.|\s[-–—]\s|\s+n[ºo°]|\s+no\s|\s+na\s|\s+nas\s|\s+nos\s|\s+do\s+bairro|\s+bairro|\s+entre|\s+altura|\s+esquina|\s+em\s+frente|\s+pr[oó]xim|\s+junto|$))",
                    re.UNICODE)
PREF_BAIRRO = r"(?:Jardim|Jd\.?|Vila|Vl\.?|Parque|Pq\.?|Residencial|Res\.?|Conjunto Habitacional|Conj\.?|Chácara|Chácaras|Núcleo Residencial|Bairro|Distrito de|Cidade|Recanto|Loteamento|Condomínio|Sítio|Sitio)"
RE_BAIRRO = re.compile(r"(?:bairro\s+|no\s+|na\s+|do\s+|da\s+)?(" + PREF_BAIRRO +
                       r"\s+[A-ZÁÉÍÓÚÂÊÔÃÕÇ][\wÁÉÍÓÚÂÊÔÃÕÇáéíóúâêôãõç'\.]*(?:\s+(?:[A-ZÁÉÍÓÚÂÊÔÃÕÇIVX][\wÁÉÍÓÚÂÊÔÃÕÇáéíóúâêôãõç'\.]*|de|do|da|dos|das|e)){0,5})")
RE_DISTRITO = re.compile(r"\b(Barão Geraldo|Sousas|Joaquim Egídio|Nova Aparecida|Campo Grande|Ouro Verde|Centro|Cambuí|Taquaral|Guanabara|Bonfim|Botafogo|Castelo|Swift|Ponte Preta|São Bernardo|Proença|Nova Campinas|Flamboyant|Vila Industrial|Vila Itapura|Ouro Branco|Satélite Íris|Florence|DIC I|DIC II|DIC III|DIC IV|DIC V|DIC VI|Cidade Singer|Real Parque)\b")
RE_NO_BAIRRO = re.compile(r"\b[Bb]airro\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ][^,;:().\n]{1,50}?)(?=\s*(?:,|;|\(|\.|\s[-–—]\s|\s+em\s|\s+nesta|\s+neste|\s+desta|\s+da\s+cidade|$))")
ABREV = {"jd": "Jardim", "jd.": "Jardim", "vl": "Vila", "vl.": "Vila", "pq": "Parque", "pq.": "Parque",
         "res": "Residencial", "res.": "Residencial", "conj": "Conjunto Habitacional",
         "conj.": "Conjunto Habitacional", "sitio": "Sítio"}


def limpa_nome(s):
    s = re.sub(r"\s+", " ", s).strip(" .-–—")
    s = re.sub(r"\s+(de|do|da|dos|das|e)$", "", s, flags=re.I)
    partes = s.split(" ", 1)
    if partes and partes[0].lower() in ABREV:
        partes[0] = ABREV[partes[0].lower()]
    return " ".join(partes)


def extrai_local(ementa):
    rua = None
    m = RE_RUA.search(ementa or "")
    if m:
        tipo = m.group(0).split()[0].rstrip(".")
        tipo = {"R": "Rua", "Av": "Avenida", "Al": "Alameda", "Tv": "Travessa", "Rod": "Rodovia",
                "Pça": "Praça"}.get(tipo, tipo)
        rua = limpa_nome(f"{tipo} {m.group(1)}")
        if len(rua) < 7:
            rua = None
    bairro = None
    mb = RE_NO_BAIRRO.search(ementa or "")
    if mb:
        bairro = limpa_nome(mb.group(1))
    for b in ([] if bairro else RE_BAIRRO.finditer(ementa or "")):
        cand = limpa_nome(b.group(1))
        if cand.lower().startswith("bairro "):
            cand = cand[7:]
        if rua and cand in rua:
            continue
        if len(cand.split()) >= 2:
            bairro = cand
            break
    if not bairro:
        d = RE_DISTRITO.search(re.sub(re.escape(rua), " ", ementa) if rua else (ementa or ""))
        if d:
            bairro = d.group(1)
    return rua, bairro


# --------------------------------------------------------- coleta
def coleta():
    print(f"Lendo {API}")
    # 1) tipos de matéria
    tipos = {}
    for t in todas_paginas("materia/tipomaterialegislativa"):
        cat = categoria_do_tipo(t.get("descricao", ""), t.get("sigla", ""))
        if cat:
            tipos[t["id"]] = {"sigla": t.get("sigla"), "descricao": t.get("descricao"), "cat": cat}
    print("Tipos usados:", ", ".join(f"{v['sigla']}={v['cat']}" for v in tipos.values()))

    # 2) partidos e filiações
    partidos = {p["id"]: p.get("sigla") for p in todas_paginas("parlamentares/partido")}
    filiacao_atual = {}
    for f in todas_paginas("parlamentares/filiacao"):
        if not f.get("data_desfiliacao"):
            filiacao_atual[f["parlamentar"]] = partidos.get(f.get("partido"), "")

    # 3) vereadores (ativos e quem passou pelo mandato)
    parlamentares = {}
    for p in todas_paginas("parlamentares/parlamentar"):
        parlamentares[p["id"]] = {
            "nome": p.get("nome_parlamentar") or p.get("nome_completo"),
            "foto": p.get("fotografia") or "",
            "ativo": bool(p.get("ativo")),
            "partido": filiacao_atual.get(p["id"], ""),
        }

    # 4) autores (liga autor -> parlamentar)
    try:
        tipo_parl = {t["id"] for t in todas_paginas("base/tipoautor")
                     if "parlamentar" in sem_acento(t.get("descricao", ""))}
    except RuntimeError:
        tipo_parl = set()
    autores = {}
    for a in todas_paginas("base/autor"):
        autores[a["id"]] = {"nome": a.get("nome"), "parlamentar": None}
        oid = a.get("object_id")
        if oid in parlamentares and (a.get("tipo") in tipo_parl or
                                     sem_acento(a.get("nome", "")) == sem_acento(parlamentares[oid]["nome"])):
            autores[a["id"]]["parlamentar"] = oid
    # casa por nome quando o vínculo não veio
    por_nome = {sem_acento(v["nome"]): k for k, v in parlamentares.items()}
    for a in autores.values():
        if a["parlamentar"] is None:
            a["parlamentar"] = por_nome.get(sem_acento(a["nome"]))

    # 5) matérias
    cache = json.load(open(CACHE_ARQ, encoding="utf-8")) if os.path.exists(CACHE_ARQ) else {}
    materias = []
    for tipo_id, tipo in tipos.items():
        for ano in ANOS:
            n = 0
            for m in todas_paginas("materia/materialegislativa", tipo=tipo_id, ano=ano):
                data = (m.get("data_apresentacao") or "")[:10]
                if data and data < INICIO:
                    continue
                ids_aut = m.get("autores")
                if not ids_aut:
                    chave = str(m["id"])
                    if chave not in cache:
                        cache[chave] = [x.get("autor") for x in
                                        todas_paginas("materia/autoria", materia=m["id"])]
                    ids_aut = cache[chave]
                materias.append({
                    "id": m["id"], "tipo": tipo["sigla"], "cat": tipo["cat"],
                    "numero": m.get("numero"), "ano": m.get("ano"), "data": data,
                    "ementa": re.sub(r"\s+", " ", m.get("ementa") or "").strip(),
                    "autores": [a for a in ids_aut if a in autores or str(a) in map(str, autores)],
                })
                n += 1
            if n:
                print(f"  {tipo['sigla']} {ano}: {n}")
    json.dump(cache, open(CACHE_ARQ, "w", encoding="utf-8"))
    return parlamentares, autores, materias


# ------------------------------------------------------- montagem
def monta(parlamentares, autores, materias):
    autores = {int(k): v for k, v in autores.items()}
    vereadores = defaultdict(lambda: Counter())
    temas_ver = defaultdict(Counter)
    propostas = []
    for m in materias:
        rua, bairro = extrai_local(m["ementa"])
        tema = tema_de(m["ementa"])
        pids = []
        for a in m["autores"]:
            pid = autores.get(int(a), {}).get("parlamentar")
            if pid and pid not in pids:
                pids.append(pid)
        for pid in pids:
            vereadores[pid][m["cat"]] += 1
            vereadores[pid]["total"] += 1
            temas_ver[pid][tema] += 1
        propostas.append({
            "id": m["id"], "t": m["tipo"], "c": m["cat"], "n": m["numero"], "a": m["ano"],
            "d": m["data"], "e": m["ementa"], "r": rua, "b": bairro, "tm": tema, "v": pids,
        })
    propostas.sort(key=lambda p: (p["d"] or "", p["id"]), reverse=True)

    lista_ver = []
    for pid, info in parlamentares.items():
        cont = vereadores.get(pid)
        if not cont and not info["ativo"]:
            continue
        cont = cont or Counter()
        lista_ver.append({
            "id": pid, "nome": info["nome"], "partido": info["partido"],
            "ativo": info["ativo"], "total": cont["total"], "pedido": cont["pedido"],
            "cobranca": cont["cobranca"], "homenagem": cont["homenagem"], "lei": cont["lei"],
            "temas": temas_ver[pid].most_common(3),
        })
    lista_ver.sort(key=lambda v: -v["total"])

    # "O problema que não some": mesma rua + mesmo tema pedidos várias vezes
    grupos = defaultdict(list)
    for p in propostas:
        if p["r"] and p["c"] in ("pedido", "cobranca"):
            grupos[(sem_acento(p["r"]), p["tm"])].append(p)
    repetidos = []
    for (_, tema), ps in grupos.items():
        if len(ps) >= CONFIG.get("minimo_repeticoes", 3):
            datas = sorted(p["d"] for p in ps if p["d"])
            bairros = Counter(p["b"] for p in ps if p["b"])
            repetidos.append({
                "rua": ps[0]["r"], "bairro": bairros.most_common(1)[0][0] if bairros else "",
                "tema": tema, "vezes": len(ps),
                "vereadores": len({v for p in ps for v in p["v"]}),
                "de": datas[0] if datas else "", "ate": datas[-1] if datas else "",
                "ids": [p["id"] for p in ps],
            })
    repetidos.sort(key=lambda r: -r["vezes"])

    agora = datetime.now(BRT)
    return {
        "cidade": CONFIG["cidade"],
        "sapl": BASE,
        "atualizado": agora.isoformat(timespec="minutes"),
        "inicio_mandato": INICIO,
        "subsidio_mensal": CONFIG.get("subsidio_mensal"),
        "fonte_subsidio": CONFIG.get("fonte_subsidio", ""),
        "exemplo": False,
        "vereadores": lista_ver,
        "propostas": propostas,
        "repetidos": repetidos[:60],
    }


if __name__ == "__main__":
    parl, aut, mats = coleta()
    dados = monta(parl, aut, mats)
    with open(SAIDA, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, separators=(",", ":"))
    print(f"OK: {len(dados['propostas'])} propostas, {len(dados['vereadores'])} vereadores, "
          f"{len(dados['repetidos'])} ruas com pedido repetido -> data.json")
