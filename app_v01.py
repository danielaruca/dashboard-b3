import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st
import pandas as pd
import requests
from lightweight_charts_v5 import lightweight_charts_v5_component
import streamlit.components.v1 as components


# Imports e função de busca de notícias
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote


# Motor matemático de Opções e Vencimentos B3
import math
import calendar
import altair as alt # desenhar e sobrepor linhas verticais marcadas com rótulos no gráfico de Payoff

LETRAS_PUT_B3 = {
    1: "M", 2: "N", 3: "O", 4: "P", 5: "Q", 6: "R",
    7: "S", 8: "T", 9: "U", 10: "V", 11: "W", 12: "X",
}

def proximos_vencimentos_b3(qtd: int = 4) -> list[dict]:
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    vencimentos = []
    ano, mes = hoje.year, hoje.month

    while len(vencimentos) < qtd:
        cal = calendar.monthcalendar(ano, mes)
        sextas = [semana[calendar.FRIDAY] for semana in cal if semana[calendar.FRIDAY] != 0]
        terceira_sexta = datetime(ano, mes, sextas[2]).date()

        if terceira_sexta > hoje:
            dias_corridos = (terceira_sexta - hoje).days
            dias_uteis_est = max(1, round(dias_corridos * (252 / 365)))
            letra = LETRAS_PUT_B3[mes]
            vencimentos.append({
                "rotulo": f"Série {letra} • {terceira_sexta.strftime('%d/%m/%Y')} ({dias_corridos}d corridos / ~{dias_uteis_est} du)",
                "data": terceira_sexta,
                "letra": letra,
                "dias_corridos": dias_corridos,
                "dias_uteis": dias_uteis_est,
            })

        mes += 1
        if mes > 12:
            mes = 1
            ano += 1

    return vencimentos

def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)

def black_scholes_put(S: float, K: float, T: float, r: float, sigma: float) -> dict:
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        intrinseco = max(0.0, K - S)
        return {"premio": intrinseco, "delta": -1.0 if S < K else 0.0, "theta_dia": 0.0, "pop": 100.0 if S >= K else 0.0}

    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)

    premio = K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
    delta = _norm_cdf(d1) - 1.0  # Negativo para Put (ex: -0.25)
    theta_anual = (
        -(S * _norm_pdf(d1) * sigma) / (2.0 * math.sqrt(T))
        + r * K * math.exp(-r * T) * _norm_cdf(-d2)
    )
    theta_dia = theta_anual / 252.0
    pop = _norm_cdf(d2) * 100.0  # Probabilidade estimada de expirar OTM (sem exercício)

    return {"premio": max(0.01, premio), "delta": delta, "theta_dia": theta_dia, "pop": pop}

def calcular_iv_put(premio_mercado: float, S: float, K: float, T: float, r: float) -> float:
    if premio_mercado <= max(0.0, K - S) or T <= 0:
        return 0.0
    sigma = 0.35
    for _ in range(50):
        res = black_scholes_put(S, K, T, r, sigma)
        diff = res["premio"] - premio_mercado
        if abs(diff) < 1e-4:
            break
        d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
        vega = S * _norm_pdf(d1) * math.sqrt(T)
        if vega < 1e-6:
            break
        sigma = max(0.05, min(3.0, sigma - diff / vega))
    return sigma * 100.0


@st.cache_data(ttl=900, show_spinner=False)
def buscar_noticias_rss(consulta: str, limite: int = 12) -> list[dict]:
    query_codificada = quote(consulta)
    base_rss = "/".join(["https://news.google.com", "rss", "search"])
    url = f"{base_rss}?q={query_codificada}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
    headers = {"User-Agent": "Mozilla/5.0"}

    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        raiz = ET.fromstring(resp.content)
    except Exception:
        return []

    noticias = []
    for item in raiz.findall(".//item")[:40]:
        titulo_bruto = item.findtext("title", default="")
        link = item.findtext("link", default="")
        pub_date = item.findtext("pubDate", default="")
        fonte_tag = item.find("source")
        fonte = fonte_tag.text if fonte_tag is not None else ""

        if fonte and titulo_bruto.endswith(f" - {fonte}"):
            titulo = titulo_bruto[: -(len(fonte) + 3)]
        else:
            titulo = titulo_bruto

        try:
            dt_pub = parsedate_to_datetime(pub_date)
            data_fmt = dt_pub.strftime("%d/%m/%Y %H:%M")
            ts_ordem = dt_pub.timestamp()
        except Exception:
            data_fmt = pub_date
            ts_ordem = 0.0

        noticias.append({
            "titulo": titulo,
            "link": link,
            "fonte": fonte or "Portal Financeiro",
            "data": data_fmt,
            "ts": ts_ordem,
        })

    # Ordena rigorosamente da notícia mais recente para a mais antiga
    noticias.sort(key=lambda x: x["ts"], reverse=True)
    return noticias[:limite]


@st.cache_data(ttl=1800, show_spinner=False)
def buscar_serie_bcb(codigo_serie: int, dias_atras: int = 400) -> list[dict]:
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo"))
    inicio = hoje - timedelta(days=dias_atras)
    url = "/".join([
        "https://api.bcb.gov.br",
        "dados",
        "serie",
        f"bcdata.sgs.{codigo_serie}",
        "dados",
    ])
    params = {
        "formato": "json",
        "dataInicial": inicio.strftime("%d/%m/%Y"),
        "dataFinal": hoje.strftime("%d/%m/%Y"),
    }
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=12)
        resp.raise_for_status()
        dados = resp.json()
        return dados if isinstance(dados, list) else []
    except Exception:
        return []


@st.cache_data(ttl=300, show_spinner=False)
def buscar_cambio_e_ouro() -> dict:
    resultado = {}
    headers = {"User-Agent": "Mozilla/5.0"}

    # 1. Dólar (Série 1 - BCB) e Euro (Série 21619 - BCB)
    for chave, serie_id in [("USDBRL", 1), ("EURBRL", 21619)]:
        serie = buscar_serie_bcb(serie_id, dias_atras=15)
        if len(serie) >= 2:
            ult = float(serie[-1]["valor"])
            ant = float(serie[-2]["valor"])
            pct = ((ult - ant) / ant) * 100.0 if ant > 0 else 0.0
            resultado[chave] = {"bid": ult, "pctChange": pct}
        elif len(serie) == 1:
            resultado[chave] = {"bid": float(serie[-1]["valor"]), "pctChange": 0.0}

    # 2. Bitcoin (BTC/BRL) via CoinGecko Public API (sem bloqueio geográfico nos EUA ou Brasil)
    try:
        host_cg = ".".join(["api", "coingecko", "com"])
        url_btc = "/".join([f"https://{host_cg}", "api", "v3", "simple", "price"])
        resp_btc = requests.get(
            url_btc,
            params={
                "ids": "bitcoin",
                "vs_currencies": "brl",
                "include_24hr_change": "true",
            },
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        if resp_btc.status_code == 200:
            btc_info = resp_btc.json().get("bitcoin", {})
            ult_btc = float(btc_info.get("brl", 0.0))
            pct_btc = float(btc_info.get("brl_24h_change", 0.0))
            if ult_btc > 0:
                resultado["BTCBRL"] = {"bid": ult_btc, "pctChange": pct_btc}
    except Exception:
        pass



    # 3. Petróleo Brent Real (US$/barril) via Yahoo Finance Chart API (BZ=F)
    try:
        host_yf = ".".join(["query1", "finance", "yahoo", "com"])
        url_brent = "/".join([f"https://{host_yf}", "v8", "finance", "chart", "BZ=F"])
        resp_brent = requests.get(
            url_brent,
            params={"range": "5d", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=10,
        )
        if resp_brent.status_code == 200:
            meta = resp_brent.json()["chart"]["result"][0]["meta"]
            ult_brent = float(meta.get("regularMarketPrice", 0.0))
            ant_brent = float(meta.get("chartPreviousClose", meta.get("previousClose", 0.0)))
            if ult_brent > 0:
                pct_brent = ((ult_brent - ant_brent) / ant_brent) * 100.0 if ant_brent > 0 else 0.0
                resultado["BRENT"] = {"bid": ult_brent, "pctChange": pct_brent}
    except Exception:
        pass

    return resultado



st.set_page_config(layout="wide", page_title="Análise Técnica B3 (Brapi)")

st.markdown(
    """
    <style>
        .block-container,
        [data-testid="stMainBlockContainer"] {
            padding-top: 0.4rem !important;
            padding-bottom: 1rem !important;
            padding-left: 2.60rem !important;
            padding-right: 1.25rem !important;
            max-width: 100% !important;
        }
        iframe {
            border: 1px solid #2A2E39;
            border-radius: 8px;
        }
        /* Aumenta levemente o tamanho e respiro do texto das abas */
        button[data-baseweb="tab"] p {
            font-size: 1.05rem;
            font-weight: 600;
        }
        /* Compacta o espaçamento vertical dos itens da Watchlist na Sidebar */
        [data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
            gap: 0.25rem;
        }
        [data-testid="stSidebar"] .stButton button {
            padding-top: 0.15rem;
            padding-bottom: 0.15rem;
            min-height: 2.0rem;
        }
        /* Estiliza os 3 botões do cabeçalho da Watchlist como texto clicável (estilo TradingView) */
        [data-testid="stSidebar"] div[data-testid="stHorizontalBlock"]:has(button[kind="tertiary"]) {
            border-bottom: 1px solid #2A2E39;
            padding-bottom: 2px;
            margin-top: 6px;
            margin-bottom: 8px;
        }
        [data-testid="stSidebar"] button[kind="tertiary"] {
            padding: 0px 2px;
            min-height: 1.5rem;
            font-size: 0.75rem;
            font-weight: 600;
            color: #8A93A6;
        }
        [data-testid="stSidebar"] button[kind="tertiary"]:hover {
            color: #FFFFFF;
        }
        /* Tipografia moderna e hover para os títulos das notícias */
        a.noticia-titulo {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            font-size: 0.98rem;
            font-weight: 500;
            letter-spacing: -0.01em;
            color: #E2E8F0 !important;
            text-decoration: none !important;
            display: inline-block;
            transition: color 0.15s ease;
        }
        a.noticia-titulo:hover {
            color: #4DA6FF !important;
            text-decoration: underline !important;
        }






        /* Deixa a barra superior nativa transparente e sem bloquear cliques nas abas */
        header[data-testid="stHeader"] {
            background: transparent !important;
            pointer-events: none !important;
        }
        header[data-testid="stHeader"] button,
        header[data-testid="stHeader"] [data-testid="stToolbar"] {
            pointer-events: auto !important;
        }
        /* Sobe a faixa de abas para a mesma linha do cabeçalho superior, parando antes de Deploy */
        div[data-testid="stTabs"] [role="tablist"] {
            position: sticky !important;
            top: 0.15rem !important;
            margin-top: -2.35rem !important;
            margin-right: 7.5rem !important;
            background-color: #0E1117 !important;
            z-index: 999990 !important;
            padding: 4px 0 !important;
            border-bottom: none !important;
        }
        [data-testid="stSidebarHeader"] {
            height: 2.2rem !important;
            padding-top: 0.35rem !important;
            padding-bottom: 0 !important;
        }


        
        
        /* Diminui a largura da Sidebar apenas quando aberta (sem impedir de recolher) */
        section[data-testid="stSidebar"][aria-expanded="true"] {
            width: 17.5rem !important;
            min-width: 17.5rem !important;
        }
        /* Compacta levemente as margens laterais internas da Sidebar */
        [data-testid="stSidebarUserContent"] {
            padding-left: 0.75rem !important;
            padding-right: 0.75rem !important;
            padding-top: 0.25rem !important;
        }



    </style>
    """,
    unsafe_allow_html=True,
)



MEU_TOKEN_BRAPI = st.secrets.get("BRAPI_TOKEN", "")

@st.cache_data(ttl=3600, show_spinner=False)
def _requisitar_brapi(ticker_limpo: str, periodo: str, intervalo: str, token: str) -> dict:
    url = "/".join(["https://brapi.dev", "api", "quote", ticker_limpo])
    ativos_teste = {"PETR4", "VALE3", "ITUB4", "MGLU3"}
    periodos_gratis = ["1mo", "3mo"]

    params = {"range": periodo, "interval": intervalo}
    if token and not (ticker_limpo in ativos_teste and periodo not in periodos_gratis):
        params["token"] = token

    resp = requests.get(url, params=params, timeout=15)
    if resp.status_code != 200:
        try:
            msg = resp.json().get("message", f"Erro HTTP {resp.status_code}")
        except Exception:
            msg = f"Erro HTTP {resp.status_code}"
        raise RuntimeError(msg)

    dados = resp.json()
    resultados = dados.get("results", [])
    if not resultados or "historicalDataPrice" not in resultados[0]:
        raise RuntimeError("A resposta da Brapi não retornou histórico de preços.")
    return dados











@st.cache_data(ttl=3600, show_spinner=False)
def _requisitar_yahoo_historico(ticker_limpo: str, periodo: str, intervalo: str) -> pd.DataFrame:
    host_yf = ".".join(["query1", "finance", "yahoo", "com"])
    url_yf = "/".join([f"https://{host_yf}", "v8", "finance", "chart", f"{ticker_limpo}.SA"])
    headers_yf = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }

    resp = requests.get(
        url_yf,
        params={"range": periodo, "interval": intervalo},
        headers=headers_yf,
        timeout=12,
    )
    resp.raise_for_status()
    res = resp.json().get("chart", {}).get("result", [])
    if not res:
        return pd.DataFrame()

    bloco = res[0]
    meta = bloco.get("meta") or {}
    timestamps = bloco.get("timestamp") or []
    quote = (bloco.get("indicators", {}).get("quote") or [{}])[0]
    adj_list = (bloco.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose")

    if not timestamps or not quote:
        return pd.DataFrame()

    df_yf = pd.DataFrame({
        "date": timestamps,
        "open": quote.get("open"),
        "high": quote.get("high"),
        "low": quote.get("low"),
        "close": quote.get("close"),
        "volume": quote.get("volume"),
    })
    if adj_list and len(adj_list) == len(df_yf):
        df_yf["adjustedClose"] = adj_list

    # Remove eventuais velas incompletas/vazias antes de sincronizar o último pregão
    df_yf = df_yf.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)

    # Sincroniza a cotação mais recente com meta.regularMarketPrice (evita atraso de fechamento do candle)
    preco_mercado = meta.get("regularMarketPrice")
    ts_mercado = meta.get("regularMarketTime")
    if preco_mercado and not df_yf.empty:
        preco_f = float(preco_mercado)
        dt_ult_serie = pd.to_datetime(df_yf.loc[df_yf.index[-1], "date"], unit="s").date()
        dt_mercado = pd.to_datetime(ts_mercado, unit="s").date() if ts_mercado else dt_ult_serie

        # Se o pregão mais recente ainda não entrou como linha na série histórica, cria a vela do dia
        if dt_mercado > dt_ult_serie and intervalo == "1d":
            nova_linha = {
                "date": int(ts_mercado),
                "open": preco_f,
                "high": preco_f,
                "low": preco_f,
                "close": preco_f,
                "volume": 0,
            }
            if "adjustedClose" in df_yf.columns:
                nova_linha["adjustedClose"] = preco_f
            df_yf = pd.concat([df_yf, pd.DataFrame([nova_linha])], ignore_index=True)
        else:
            df_yf.loc[df_yf.index[-1], "close"] = preco_f
            if "adjustedClose" in df_yf.columns:
                df_yf.loc[df_yf.index[-1], "adjustedClose"] = preco_f
            if preco_f > float(df_yf.loc[df_yf.index[-1], "high"]):
                df_yf.loc[df_yf.index[-1], "high"] = preco_f
            if preco_f < float(df_yf.loc[df_yf.index[-1], "low"]):
                df_yf.loc[df_yf.index[-1], "low"] = preco_f

    return df_yf













def carregar_dados_brapi(ticker: str, periodo: str, intervalo: str, token: str = "") -> tuple[pd.DataFrame, str]:
    ticker_limpo = ticker.replace(".SA", "").strip().upper()
    df = pd.DataFrame()
    erro_brapi = ""
    fonte_usada = "Brapi"

    # 1. Tenta primeiro pela Brapi
    try:
        dados = _requisitar_brapi(ticker_limpo, periodo, intervalo, token)
        historico = dados["results"][0]["historicalDataPrice"]
        df = pd.DataFrame(historico)
        fonte_usada = "Brapi"
    except Exception as e:
        erro_brapi = str(e)

    # 2. Fallback automático para Yahoo Finance (.SA)
    if df.empty:
        try:
            df = _requisitar_yahoo_historico(ticker_limpo, periodo, intervalo)
            fonte_usada = "Yahoo Finance"
        except Exception as e_yf:
            return pd.DataFrame(), f"Brapi: {erro_brapi} | Yahoo: {e_yf}"

    if df.empty:
        return df, erro_brapi or "Histórico vazio para este ativo/período."




    df["time"] = pd.to_datetime(df["date"], unit="s").dt.strftime("%Y-%m-%d")
    df = df.sort_values("time").drop_duplicates(subset=["time"]).reset_index(drop=True)

    colunas_preco = ["open", "high", "low", "close"]
    for col in colunas_preco:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=colunas_preco)
    df = df[(df["open"] > 0) & (df["high"] > 0) & (df["low"] > 0) & (df["close"] > 0)].copy()

    if "adjustedClose" in df.columns:
        df["adjustedClose"] = pd.to_numeric(df["adjustedClose"], errors="coerce").fillna(df["close"])
        df.loc[df["adjustedClose"] <= 0, "adjustedClose"] = df["close"]
        fator_ajuste = df["adjustedClose"] / df["close"]
        df["open"] = df["open"] * fator_ajuste
        df["high"] = df["high"] * fator_ajuste
        df["low"] = df["low"] * fator_ajuste
        df["close"] = df["adjustedClose"]

    df["EMA_17"] = df["close"].ewm(span=17, adjust=False).mean()
    df["EMA_72"] = df["close"].ewm(span=72, adjust=False).mean()
    df["EMA_9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["close"].ewm(span=21, adjust=False).mean()

    delta = df["close"].diff()
    ganho = delta.where(delta > 0, 0.0).ewm(alpha=1 / 14, adjust=False).mean()
    perda = (-delta.where(delta < 0, 0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["RSI"] = 100 - (100 / (1 + (ganho / perda)))

    df.attrs["fonte"] = fonte_usada
    df.attrs["erro_brapi"] = erro_brapi

    return df, ""














import json

# Como o app agora carrega a carteira_b3 salva automaticamente no Supabase em tempo real,
# quando quiser voltar para os 29 ativos no futuro, basta descomentar a lista completa,
# comentar a reduzida e clicar novamente em ↩️ Padrão, no ⚙️ Gerenciar Watchlist B3 para carregar a nova lista

# #--- LISTA COMPLETA DE PRODUÇÃO (29 ATIVOS) ---
LISTA_CARTEIRA_PADRAO = [
    "BOVA11", "B3SA3", "BBAS3", "BBDC4", "BEEF3", "BPAC11", "BRAV3",
    "CMIN3", "CSNA3", "CYRE3", "DIRR3", "EGIE3", "EQTL3", "GGBR4",
    "HYPE3", "ITUB4", "KLBN11", "MBRF3", "MRVE3", "PETR4", "PRIO3",
    "RADL3", "RENT3", "SMAL11", "USIM5", "VALE3", "VAMO3", "VBBR3", "WEGE3",
]

# # --- LISTA REDUZIDA DE DESENVOLVIMENTO (6 ATIVOS) ---
# LISTA_CARTEIRA_PADRAO = [
#     "BOVA11", "BBAS3", "ITUB4", "MRVE3", "PETR4", "VALE3",
# ]


SUPABASE_URL = st.secrets.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = st.secrets.get("SUPABASE_KEY", "")

# Supabase salva as alterações automaticamente em tempo real
def _supabase_headers() -> dict:
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }

def carregar_estado_supabase() -> dict:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return {}
    url = "/".join([SUPABASE_URL, "rest", "v1", "estado_app_b3"])
    try:
        resp = requests.get(
            url,
            params={"id": "eq.perfil_principal", "select": "dados"},
            headers=_supabase_headers(),
            timeout=10,
        )
        if resp.status_code == 200:
            linhas = resp.json()
            if isinstance(linhas, list) and len(linhas) > 0 and isinstance(linhas[0], dict):
                return linhas[0].get("dados") or {}
    except Exception as e:
        st.toast(f"Erro ao ler Supabase: {e}", icon="⚠️")
    return {}

def salvar_estado_supabase() -> bool:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False
    url = "/".join([SUPABASE_URL, "rest", "v1", "estado_app_b3"])
    pacote = {
        "carteira_b3": st.session_state.get("carteira_b3", list(LISTA_CARTEIRA_PADRAO)),
        "cfg_alertas": st.session_state.get("cfg_alertas", {}),
        "alertas_preco": st.session_state.get("alertas_preco", []),
        "puts_vendidas": st.session_state.get("puts_vendidas", []),
        "acoes_carteira": st.session_state.get("acoes_carteira", []),
        "ideias_app": st.session_state.get("ideias_app", []),
    }


    payload = {
        "id": "perfil_principal",
        "dados": pacote,
        "atualizado_em": datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(),
    }
    try:
        resp = requests.post(
            url,
            params={"on_conflict": "id"},
            headers=_supabase_headers(),
            json=payload,
            timeout=10,
        )
        if resp.status_code in (200, 201, 204):
            return True
        st.toast(f"Supabase recusou gravação ({resp.status_code}): {resp.text}", icon="⚠️")
        return False
    except Exception as e:
        st.toast(f"Erro de conexão Supabase: {e}", icon="⚠️")
        return False





if "supabase_carregado" not in st.session_state:
    dados_nuvem = carregar_estado_supabase()
    if dados_nuvem:
        if dados_nuvem.get("carteira_b3"):
            st.session_state["carteira_b3"] = dados_nuvem["carteira_b3"]
        if dados_nuvem.get("cfg_alertas"):
            st.session_state["cfg_alertas"] = dados_nuvem["cfg_alertas"]
        if "alertas_preco" in dados_nuvem:
            st.session_state["alertas_preco"] = dados_nuvem["alertas_preco"]
        if "puts_vendidas" in dados_nuvem:
            st.session_state["puts_vendidas"] = dados_nuvem["puts_vendidas"]
        if "acoes_carteira" in dados_nuvem:
            st.session_state["acoes_carteira"] = dados_nuvem["acoes_carteira"]
        if "ideias_app" in dados_nuvem:
            st.session_state["ideias_app"] = dados_nuvem["ideias_app"]
    st.session_state["supabase_carregado"] = True

if "carteira_b3" not in st.session_state:
    st.session_state["carteira_b3"] = list(LISTA_CARTEIRA_PADRAO)
if "cfg_alertas" not in st.session_state:
    st.session_state["cfg_alertas"] = {
        "rsi_sobrevenda": 30.0,
        "rsi_sobrecompra": 70.0,
        "vol_minimo": 150.0,
        "mon_ema_9_21": True,
        "mon_ema_17_72": True,
    }
if "alertas_preco" not in st.session_state:
    st.session_state["alertas_preco"] = []
if "puts_vendidas" not in st.session_state:
    st.session_state["puts_vendidas"] = []
if "acoes_carteira" not in st.session_state:
    st.session_state["acoes_carteira"] = []
if "ideias_app" not in st.session_state:
    st.session_state["ideias_app"] = []


LISTA_CARTEIRA_B3 = st.session_state["carteira_b3"]


if "ativo_selecionado" not in st.session_state:
    st.session_state["ativo_selecionado"] = "PETR4"


@st.cache_data(ttl=21600, show_spinner=False)
def carregar_fundamentos_brapi(ticker: str, token: str = "") -> tuple[dict, str]:
    ticker_limpo = ticker.replace(".SA", "").strip().upper()
    url_brapi = "/".join(["https://brapi.dev", "api", "quote", ticker_limpo])
    ativos_teste = {"PETR4", "VALE3", "ITUB4", "MGLU3"}

    params = {
        "modules": "summaryProfile,defaultKeyStatistics,financialData,incomeStatementHistory",
        "dividends": "true",
    }
    if token and ticker_limpo not in ativos_teste:
        params["token"] = token

    # 1. Tenta primeiro pela Brapi
    try:
        resp = requests.get(url_brapi, params=params, timeout=12)
        if resp.status_code == 200:
            resultados = resp.json().get("results", [])
            if resultados:
                item = resultados[0]
                if item.get("defaultKeyStatistics") or item.get("financialData"):
                    item["_fonte"] = "Brapi API"
                    return item, ""
    except Exception:
        pass

    # 2. Fallback automático via Yahoo Finance (.SA)
    try:
        sess = requests.Session()
        headers_yf = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        host_fc = ".".join(["fc", "yahoo", "com"])
        host_q1 = ".".join(["query1", "finance", "yahoo", "com"])
        host_q2 = ".".join(["query2", "finance", "yahoo", "com"])

        sess.get(f"https://{host_fc}", headers=headers_yf, timeout=8)
        url_crumb = "/".join([f"https://{host_q1}", "v1", "test", "getcrumb"])
        crumb_resp = sess.get(url_crumb, headers=headers_yf, timeout=8)
        crumb = crumb_resp.text.strip() if crumb_resp.status_code == 200 else ""

        url_yf = "/".join([f"https://{host_q2}", "v10", "finance", "quoteSummary", f"{ticker_limpo}.SA"])
        params_yf = {
            "modules": "summaryProfile,defaultKeyStatistics,financialData,price,summaryDetail,incomeStatementHistory"
        }
        if crumb:
            params_yf["crumb"] = crumb

        resp_yf = sess.get(url_yf, params=params_yf, headers=headers_yf, timeout=12)
        if resp_yf.status_code == 200:
            res_yf = resp_yf.json().get("quoteSummary", {}).get("result", [])
            if res_yf:
                bloco = res_yf[0]

                def _limpar_yf(obj):
                    if isinstance(obj, dict):
                        if "raw" in obj:
                            return obj["raw"]
                        return {k: _limpar_yf(v) for k, v in obj.items()}
                    elif isinstance(obj, list):
                        return [_limpar_yf(i) for i in obj]
                    return obj

                limpo = _limpar_yf(bloco)
                price_info = limpo.get("price") or {}
                detail_info = limpo.get("summaryDetail") or {}

                dados_unificados = {
                    "_fonte": "Yahoo Finance (Fallback)",
                    "longName": price_info.get("longName") or price_info.get("shortName") or ticker_limpo,
                    "regularMarketPrice": price_info.get("regularMarketPrice"),
                    "marketCap": price_info.get("marketCap"),
                    "priceEarnings": detail_info.get("trailingPE"),
                    "summaryProfile": limpo.get("summaryProfile") or {},
                    "defaultKeyStatistics": limpo.get("defaultKeyStatistics") or {},
                    "financialData": limpo.get("financialData") or {},
                    "incomeStatementHistory": limpo.get("incomeStatementHistory") or {},
                    "dividendsData": {"cashDividends": []},
                }
                if not dados_unificados["defaultKeyStatistics"].get("dividendYield") and detail_info.get("dividendYield"):
                    dados_unificados["defaultKeyStatistics"]["dividendYield"] = detail_info.get("dividendYield")


                # Busca histórico de dividendos (5y) no Yahoo Finance
                try:
                    url_div_yf = "/".join([f"https://{host_q1}", "v8", "finance", "chart", f"{ticker_limpo}.SA"])
                    resp_div = sess.get(
                        url_div_yf,
                        params={"range": "5y", "interval": "1d", "events": "div"},
                        headers=headers_yf,
                        timeout=8,
                    )
                    if resp_div.status_code == 200:
                        eventos_div = (
                            resp_div.json()
                            .get("chart", {})
                            .get("result", [{}])[0]
                            .get("events", {})
                            .get("dividends", {})
                        )
                        lista_divs_yf = []
                        for ts_str, info_d in eventos_div.items():
                            dt_d = datetime.fromtimestamp(int(ts_str)).strftime("%Y-%m-%d")
                            lista_divs_yf.append({
                                "paymentDate": dt_d,
                                "lastDatePrior": dt_d,
                                "label": "Dividendo / JCP",
                                "rate": float(info_d.get("amount", 0.0)),
                            })
                        dados_unificados["dividendsData"]["cashDividends"] = lista_divs_yf
                except Exception:
                    pass


                if dados_unificados["defaultKeyStatistics"] or dados_unificados["financialData"]:
                    return dados_unificados, ""
    except Exception as e:
        return {}, f"Indisponível nas fontes consultadas ({e})."

    return {}, "Módulos fundamentalistas indisponíveis para este ativo."



token_brapi = MEU_TOKEN_BRAPI


def executar_varredura_unificada():
    resultados_scan, dados_grade, erros_scan = [], [], []
    total_ativos = max(1, len(LISTA_CARTEIRA_B3))
    inicio_varredura = time.time()

    # Estimativa inicial (~0,45s por ativo na 1ª iteração, ajustada depois pelo tempo real)
    tempo_est_inicial = max(1, round(total_ativos * 0.45))
    barra = st.progress(
        0,
        text=f"⏳ Carregando carteira (0/{total_ativos}) • Tempo restante estimado: ~{tempo_est_inicial}s...",
    )

    for idx, ticker_scan in enumerate(LISTA_CARTEIRA_B3):
        if idx > 0:
            decorrido = time.time() - inicio_varredura
            media_por_ativo = decorrido / idx
            restante_seg = max(1, round(media_por_ativo * (total_ativos - idx)))
            texto_barra = (
                f"⏳ Carregando {ticker_scan} ({idx + 1}/{total_ativos}) • "
                f"Faltam ~{restante_seg}s..."
            )
        else:
            texto_barra = (
                f"⏳ Carregando {ticker_scan} (1/{total_ativos}) • "
                f"Faltam ~{tempo_est_inicial}s..."
            )

        barra.progress((idx + 1) / total_ativos, text=texto_barra)
        df_s, err_s = carregar_dados_brapi(ticker_scan, "3mo", "1d", token_brapi)

        # 👇 PONTO 1: Capture a fonte logo após carregar df_s
        fonte_s = df_s.attrs.get("fonte", "Brapi") if not df_s.empty else "Brapi"







        # Captura a URL do logo oficial (API Brapi ou CDN público sem consumo de cota)
        host_icons = ".".join(["icons", "brapi", "dev"])
        logo_url = "/".join([f"https://{host_icons}", "icons", f"{ticker_scan}.svg"])
        try:
            dados_brutos = _requisitar_brapi(ticker_scan, "3mo", "1d", token_brapi)
            logo_api = dados_brutos.get("results", [{}])[0].get("logourl", "")
            if logo_api:
                logo_url = logo_api
        except Exception:
            pass







        if not df_s.empty and len(df_s) >= 4:
            ult, pen = df_s.iloc[-1], df_s.iloc[-2]
            fech = float(ult["close"])
            var_p = ((fech - float(pen["close"])) / float(pen["close"])) * 100
            rsi_v = float(ult["RSI"])

            # Condição IFR
            cond_ifr = (
                "🔴 Sobrecompra (≥ 70)"
                if rsi_v >= 70
                else ("🟢 Sobrevenda (≤ 30)" if rsi_v <= 30 else "⚪ Zona Neutra")
            )

            # Detecção de Cruzamento EMA 17 x EMA 72 nos últimos 3 pregões
            sinal_ema = "➖ Sem cruzamento"
            for k in [-1, -2, -3]:
                ema17_atual = float(df_s.iloc[k]["EMA_17"])
                ema72_atual = float(df_s.iloc[k]["EMA_72"])
                ema17_ant = float(df_s.iloc[k - 1]["EMA_17"])
                ema72_ant = float(df_s.iloc[k - 1]["EMA_72"])

                if ema17_ant <= ema72_ant and ema17_atual > ema72_atual:
                    sinal_ema = "🟢 Cruzou p/ Cima"
                    break
                elif ema17_ant >= ema72_ant and ema17_atual < ema72_atual:
                    sinal_ema = "🔴 Cruzou p/ Baixo"
                    break

            # Detecção de Cruzamento EMA 9 x EMA 21 nos últimos 3 pregões
            sinal_ema_curta = "➖ Sem cruzamento"
            for k in [-1, -2, -3]:
                ema9_atual = float(df_s.iloc[k]["EMA_9"])
                ema21_atual = float(df_s.iloc[k]["EMA_21"])
                ema9_ant = float(df_s.iloc[k - 1]["EMA_9"])
                ema21_ant = float(df_s.iloc[k - 1]["EMA_21"])

                if ema9_ant <= ema21_ant and ema9_atual > ema21_atual:
                    sinal_ema_curta = "🟢 Cruzou p/ Cima"
                    break
                elif ema9_ant >= ema21_ant and ema9_atual < ema21_atual:
                    sinal_ema_curta = "🔴 Cruzou p/ Baixo"
                    break

            # Cálculo de Volume Relativo (vs Média Móvel de 20 dias)
            vol_relativo = 100.0
            if "volume" in df_s.columns and len(df_s) >= 20:
                media_vol_20 = float(df_s["volume"].iloc[-20:].mean())
                vol_atual = float(ult["volume"])
                if media_vol_20 > 0:
                    vol_relativo = (vol_atual / media_vol_20) * 100

            alerta_vol = f"🔥 {vol_relativo:.0f}%" if vol_relativo >= 150 else f"{vol_relativo:.0f}%"



            # 1. Alimenta Aba 2 (Scanner)
            resultados_scan.append({
                "Ativo": ticker_scan,
                "Data": ult["time"],
                "Fechamento (R$)": fech,
                "Variação (%)": var_p,
                "RSI (14)": rsi_v,
                "Condição": cond_ifr,
                "EMA 9/21 (3D)": sinal_ema_curta,
                "EMA 17/72 (3D)": sinal_ema,
                "Vol. vs MM20": alerta_vol,
                "Logo": logo_url,
                "Fonte": fonte_s,  # 👈 PONTO 2: Adicione aqui
            })

            # 2. Alimenta Aba 3 (Grade de Subplots)
            candles_sub = [
                {
                    "time": r["time"],
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                }
                for _, r in df_s.iterrows()
            ]
            dados_grade.append({
                "ativo": ticker_scan,
                "var_diaria": var_p,
                "preco_fim": fech,
                "rsi": rsi_v,
                "candles": candles_sub,
                "erro": "",
                "Fonte": fonte_s,  # 👈 PONTO 3: Adicione aqui
            })



        else:
            erros_scan.append(f"{ticker_scan}: {err_s}")
            dados_grade.append({
                "ativo": ticker_scan,
                "var_diaria": -9999.0,
                "preco_fim": 0.0,
                "rsi": 999.0,
                "candles": [],
                "erro": err_s or "Dados insuficientes",
            })

        time.sleep(0.15)

    barra.empty()
    st.toast(f"Carteira carregada em {time.time() - inicio_varredura:.1f}s!", icon="✅")
    st.session_state["df_scanner"] = pd.DataFrame(resultados_scan)
    st.session_state["dados_grade_3m"] = dados_grade
    st.session_state["erros_scanner"] = erros_scan
    st.session_state["ultima_atualizacao"] = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y %H:%M:%S")




# # Carrega os preços da Watchlist, Scanner e Subplots automaticamente na primeira abertura
# if "df_scanner" not in st.session_state:
#     executar_varredura_unificada()





#########################################################################################################


with st.sidebar:
    ativo_sb = st.session_state.get("ativo_selecionado", "PETR4")
    at_p_sb, at_v_sb = 0.0, 0.0
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        row_foco = st.session_state["df_scanner"][st.session_state["df_scanner"]["Ativo"] == ativo_sb]
        if not row_foco.empty:
            at_p_sb = float(row_foco["Fechamento (R$)"].iloc[0])
            at_v_sb = float(row_foco["Variação (%)"].iloc[0])
    cor_at_sb = "#26A69A" if at_v_sb >= 0 else "#EF5350"

    total_al_sb = 0
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        cfg_sb = st.session_state.get("cfg_alertas", {})
        p_map_sb = dict(zip(st.session_state["df_scanner"]["Ativo"], st.session_state["df_scanner"]["Fechamento (R$)"]))
        for ap_sb in st.session_state.get("alertas_preco", []):
            p_agora_sb = p_map_sb.get(ap_sb["ativo"])
            if p_agora_sb is not None and (
                (ap_sb["condicao"] == "≥" and p_agora_sb >= ap_sb["alvo"])
                or (ap_sb["condicao"] == "≤" and p_agora_sb <= ap_sb["alvo"])
            ):
                total_al_sb += 1

        for _, r_sb in st.session_state["df_scanner"].iterrows():
            rsi_sb = float(r_sb["RSI (14)"])
            vol_sb = float(str(r_sb["Vol. vs MM20"]).replace("🔥", "").replace("%", "").strip() or 0)
            if rsi_sb <= cfg_sb.get("rsi_sobrevenda", 30.0) or rsi_sb >= cfg_sb.get("rsi_sobrecompra", 70.0):
                total_al_sb += 1
            if cfg_sb.get("mon_ema_9_21", True) and r_sb["EMA 9/21 (3D)"] != "➖ Sem cruzamento":
                total_al_sb += 1
            if cfg_sb.get("mon_ema_17_72", True) and r_sb["EMA 17/72 (3D)"] != "➖ Sem cruzamento":
                total_al_sb += 1
            if vol_sb >= cfg_sb.get("vol_minimo", 150.0):
                total_al_sb += 1

    cor_al_sb = "#FFA726" if total_al_sb > 0 else "#8A93A6"
    qtd_at_sb = len(LISTA_CARTEIRA_B3)
    qtd_puts_sb = len(st.session_state.get("puts_vendidas", []))

    fx_sb = buscar_cambio_e_ouro()
    usd_sb = fx_sb.get("USDBRL", {}).get("bid", 0.0)
    usd_pct_sb = fx_sb.get("USDBRL", {}).get("pctChange", 0.0)
    cor_usd_sb = "#26A69A" if usd_pct_sb >= 0 else "#EF5350"
    brent_sb = fx_sb.get("BRENT", {}).get("bid", 0.0)

    st.markdown(
        f'<div style="font-size:0.74rem; color:#D1D4DC; line-height:1.5; margin-top:-1.85rem; margin-bottom:0.45rem; padding-bottom:0.45rem; border-bottom:1px solid #2A2E39;">'
        f'<div style="padding-right:1.6rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">'
        f'<b>Ativo em foco:</b> <span style="color:#4DA6FF; font-weight:700;">{ativo_sb}</span> (R$ {at_p_sb:.2f} <span style="color:{cor_at_sb}; font-weight:600;">{at_v_sb:+.2f}%</span>)'
        f'</div>'
        f'<div style="display:flex; align-items:center; gap:8px; margin-top:2px;">'
        f'<span style="color:{cor_al_sb}; font-weight:600;">🔔 {total_al_sb} {"alerta ativo" if total_al_sb == 1 else "alertas ativos"}</span>'
        f'<span style="color:#2A2E39;">|</span>'
        f'<span style="color:#B2B5BE;">📋 {qtd_at_sb} ativos • 🎯 {qtd_puts_sb} puts</span>'
        f'</div>'
        f'<div style="display:flex; align-items:center; justify-content:space-between; gap:6px; margin-top:4px; padding-top:4px; border-top:1px solid rgba(42,46,57,0.6); font-size:0.73rem;">'
        f'<span><b>USD/BRL:</b> R$ {usd_sb:.2f} <span style="color:{cor_usd_sb}; font-weight:600;">({usd_pct_sb:+.2f}%)</span></span>'
        f'<span style="color:#2A2E39;">|</span>'
        f'<span><b>Brent:</b> US$ {brent_sb:.2f}</span>'
        f'</div>'
        f'</div>',
        unsafe_allow_html=True,
    )



    st.header("📋 Watchlist B3")


    ult_leitura_txt = st.session_state.get("ultima_atualizacao", "")




    if st.button("🔄 Atualizar Cotações", width="stretch", key="btn_atualizar_wl"):
        _requisitar_brapi.clear()
        _requisitar_yahoo_historico.clear()
        executar_varredura_unificada()
        st.rerun()




    if ult_leitura_txt:
        st.markdown(
            f'<style>'
            f'[data-testid="stSidebar"] .st-key-btn_atualizar_wl button p {{ line-height: 1.25 !important; font-size: 0.85rem !important; }}'
            f'[data-testid="stSidebar"] .st-key-btn_atualizar_wl button p::after {{ '
            f'content: "\\A 🕒 {ult_leitura_txt}"; '
            f'white-space: pre; '
            f'font-size: 0.72rem; '
            f'font-weight: 500; '
            f'color: #4DA6FF; '
            f'}}'
            f'</style>',
            unsafe_allow_html=True,
        )










    # Busca preços, variações e gatilhos técnicos já carregados na sessão
    mapa_cotacoes = {}
    mapa_badges_wl = {}
    cfg_a = st.session_state["cfg_alertas"]



    # Mapeia os logos diretamente via CDN público (funciona mesmo antes da varredura inicial)
    host_icons_sb = ".".join(["icons", "brapi", "dev"])
    mapa_logos = {
        tk_l: "/".join([f"https://{host_icons_sb}", "icons", f"{tk_l}.svg"])
        for tk_l in LISTA_CARTEIRA_B3
    }
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        if "Logo" in st.session_state["df_scanner"].columns:
            mapa_logos.update(dict(zip(st.session_state["df_scanner"]["Ativo"], st.session_state["df_scanner"]["Logo"])))


    mapa_fontes = {}
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        if "Fonte" in st.session_state["df_scanner"].columns:
            mapa_fontes = dict(zip(st.session_state["df_scanner"]["Ativo"], st.session_state["df_scanner"]["Fonte"]))


    # Mapeie os ativos com Opções e com Ações
    ativos_com_put = {
        p.get("Ativo", "").strip().upper()
        for p in st.session_state.get("puts_vendidas", [])
        if p.get("Ativo")
    }
    ativos_com_acao = {
        a.get("Ativo", "").strip().upper()
        for a in st.session_state.get("acoes_carteira", [])
        if a.get("Ativo")
    }



    # Mapeia alvos de preço atingidos
    alvos_atingidos = set()
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        precos_atuais_map = dict(
            zip(st.session_state["df_scanner"]["Ativo"], st.session_state["df_scanner"]["Fechamento (R$)"])
        )
        for ap in st.session_state["alertas_preco"]:
            p_agora = precos_atuais_map.get(ap["ativo"])
            if p_agora is not None:
                if (ap["condicao"] == "≥" and p_agora >= ap["alvo"]) or (ap["condicao"] == "≤" and p_agora <= ap["alvo"]):
                    alvos_atingidos.add(ap["ativo"])

        for _, row in st.session_state["df_scanner"].iterrows():
            tk = row["Ativo"]
            mapa_cotacoes[tk] = (row["Fechamento (R$)"], row["Variação (%)"])

            # Define ícone de destaque prioritário na Watchlist
            rsi_val_row = float(row["RSI (14)"])
            vol_num = float(str(row["Vol. vs MM20"]).replace("🔥", "").replace("%", "").strip() or 0)
            cruz_9_21 = cfg_a["mon_ema_9_21"] and row["EMA 9/21 (3D)"] != "➖ Sem cruzamento"
            cruz_17_72 = cfg_a["mon_ema_17_72"] and row["EMA 17/72 (3D)"] != "➖ Sem cruzamento"

            if tk in alvos_atingidos:
                mapa_badges_wl[tk] = "🎯"
            elif rsi_val_row <= cfg_a["rsi_sobrevenda"]:
                mapa_badges_wl[tk] = "🟢"
            elif rsi_val_row >= cfg_a["rsi_sobrecompra"]:
                mapa_badges_wl[tk] = "🔴"
            elif cruz_9_21 or cruz_17_72:
                mapa_badges_wl[tk] = "⚡"
            elif vol_num >= cfg_a["vol_minimo"]:
                mapa_badges_wl[tk] = "🔥"


    # Estado da ordenação clicável (estilo TradingView)
    if "wl_sort_col" not in st.session_state:
        st.session_state["wl_sort_col"] = "Ativo"
        st.session_state["wl_sort_desc"] = False

    def alternar_ordenacao_wl(coluna: str):
        if st.session_state["wl_sort_col"] == coluna:
            st.session_state["wl_sort_desc"] = not st.session_state["wl_sort_desc"]
        else:
            st.session_state["wl_sort_col"] = coluna
            st.session_state["wl_sort_desc"] = coluna in ["Preço", "Var %"]

    def rotulo_coluna_wl(nome: str, chave: str) -> str:
        if st.session_state["wl_sort_col"] == chave:
            seta = "↓" if st.session_state["wl_sort_desc"] else "↑"
            return f"{nome} {seta}"
        return nome

    # Cabeçalhos clicáveis alinhados com as 3 colunas da Watchlist
    # Cabeçalhos clicáveis alinhados com as 3 colunas da Watchlist
    h_tk, h_pr, h_vr = st.columns([1.55, 0.72, 0.83])
    with h_tk:
        if st.button(rotulo_coluna_wl("Símbolo", "Ativo"), key="hdr_wl_ativo", type="tertiary", width="stretch"):
            alternar_ordenacao_wl("Ativo")
            st.rerun()
    with h_pr:
        if st.button(rotulo_coluna_wl("Preço", "Preço"), key="hdr_wl_preco", type="tertiary", width="stretch"):
            alternar_ordenacao_wl("Preço")
            st.rerun()
    with h_vr:
        if st.button(rotulo_coluna_wl("Var%", "Var %"), key="hdr_wl_var", type="tertiary", width="stretch"):
            alternar_ordenacao_wl("Var %")
            st.rerun()

    col_ativa_wl = st.session_state["wl_sort_col"]
    reverso_wl = st.session_state["wl_sort_desc"]

    if col_ativa_wl == "Ativo":
        lista_watchlist = sorted(LISTA_CARTEIRA_B3, reverse=reverso_wl)
    elif col_ativa_wl == "Preço":
        lista_watchlist = sorted(
            LISTA_CARTEIRA_B3,
            key=lambda t: mapa_cotacoes[t][0] if t in mapa_cotacoes else (-1.0 if reverso_wl else 999999.0),
            reverse=reverso_wl,
        )
    else:  # Var %
        lista_watchlist = sorted(
            LISTA_CARTEIRA_B3,
            key=lambda t: mapa_cotacoes[t][1] if t in mapa_cotacoes else (-9999.0 if reverso_wl else 9999.0),
            reverse=reverso_wl,
        )



    # Injeta os logos da Brapi diretamente dentro de cada botão da Watchlist via CSS
    regras_css_logos = [
        """
        [data-testid="stSidebar"] div[data-testid="stHorizontalBlock"]:not(:has(button[kind="tertiary"])) button {
            padding-left: 28px !important;
            justify-content: flex-start !important;
            background-repeat: no-repeat !important;
            background-position: 6px center !important;
            background-size: 16px 16px !important;
        }
        """
    ]
    for tk_css, url_css in mapa_logos.items():
        if url_css:
            regras_css_logos.append(
                f'[data-testid="stSidebar"] .st-key-wl_{tk_css} button {{ background-image: url("{url_css}") !important; }}'
            )


    for tk_f, fonte_f in mapa_fontes.items():
        if fonte_f == "Yahoo Finance":
            regras_css_logos.append(
                f'[data-testid="stSidebar"] .st-key-wl_{tk_f} {{ position: relative !important; }}'
                f'[data-testid="stSidebar"] .st-key-wl_{tk_f}::after {{ '
                f'content: "•"; position: absolute; right: -8px; top: 50%; transform: translateY(-50%); '
                f'color: #CE93D8; font-size: 0.95rem; font-weight: 900; pointer-events: none; }}'
            )


    for tk_pos in LISTA_CARTEIRA_B3:
        tem_put = tk_pos in ativos_com_put
        tem_acao = tk_pos in ativos_com_acao

        if tem_put and tem_acao:
            cor_borda_pos = "#26A69A"  # Verde: Opções + Ações em aberto
        elif tem_put:
            cor_borda_pos = "#FFA726"  # Laranja: Apenas Opções (Puts) em aberto
        elif tem_acao:
            cor_borda_pos = "#4DA6FF"  # Azul: Apenas Ações em carteira
        else:
            continue

        regras_css_logos.append(
            f'[data-testid="stSidebar"] .st-key-wl_{tk_pos} button {{ '
            f'border: 1px solid {cor_borda_pos} !important; }}'
        )




    st.markdown(f"<style>{''.join(regras_css_logos)}</style>", unsafe_allow_html=True)









    for ticker_w in lista_watchlist:
        col_tk, col_pr, col_vr = st.columns([1.55, 0.72, 0.83])

        with col_tk:
            destaque = "primary" if st.session_state["ativo_selecionado"] == ticker_w else "secondary"
            badge_w = mapa_badges_wl.get(ticker_w, "")
            rotulo_btn = f"{ticker_w} {badge_w}".strip()


            # TOOLTIP na watchlist para esclarescer informar Puts em aberto e Ações em carteira =====================
            dicas_btn = []
            if ticker_w in ativos_com_put:
                qtd_p_tk = sum(
                    1 for p in st.session_state.get("puts_vendidas", [])
                    if p.get("Ativo", "").strip().upper() == ticker_w
                )
                dicas_btn.append(f"🎯 {qtd_p_tk} Put(s) em aberto")
            if ticker_w in ativos_com_acao:
                dicas_btn.append("💼 Ações em carteira")

            help_btn = " | ".join(dicas_btn) if dicas_btn else None

            if st.button(rotulo_btn, key=f"wl_{ticker_w}", type=destaque, help=help_btn, width="stretch"):
                st.session_state["ativo_selecionado"] = ticker_w
                st.rerun()
            # ========================================================================================================


        if ticker_w in mapa_cotacoes:
            preco_w, var_w = mapa_cotacoes[ticker_w]
            cor_w = "#26A69A" if var_w >= 0 else "#EF5350"

            with col_pr:
                st.markdown(
                    f'<div style="text-align: right; font-size: 0.82rem; font-weight: 600; color: #D1D4DC; padding-top: 6px;">{preco_w:.2f}</div>',
                    unsafe_allow_html=True,
                )
            with col_vr:
                st.markdown(
                    f'<div style="text-align: right; font-size: 0.82rem; font-weight: 600; color: {cor_w}; padding-top: 6px;">{var_w:+.2f}%</div>',
                    unsafe_allow_html=True,
                )
        else:
            with col_pr:
                st.markdown('<div style="text-align: right; color: #6C7386; font-size: 0.8rem; padding-top: 6px;">--</div>', unsafe_allow_html=True)
            with col_vr:
                st.markdown('<div style="text-align: right; color: #6C7386; font-size: 0.8rem; padding-top: 6px;">--</div>', unsafe_allow_html=True)



    st.divider()
    with st.expander("⚙️ Gerenciar Watchlist B3", expanded=False):
        novo_tk = st.text_input(
            "Adicionar ticker B3:",
            placeholder="Ex: BBSE3, CXSE3, TAEE11",
            key="input_novo_tk_wl",
        ).strip().upper().replace(".SA", "")

        c_add, c_rst = st.columns(2)
        with c_add:
            if st.button("➕ Adicionar", key="btn_add_tk_wl", width="stretch"):
                if novo_tk and novo_tk not in st.session_state["carteira_b3"]:
                    st.session_state["carteira_b3"].append(novo_tk)
                    st.session_state["carteira_b3"].sort()
                    st.session_state["ativo_selecionado"] = novo_tk
                    salvar_estado_supabase()  # <-- ADICIONAR AQUI (Ponto 1)
                    executar_varredura_unificada()
                    st.rerun()
        with c_rst:
            if st.button("↩️ Padrão", key="btn_rst_tk_wl", width="stretch"):
                st.session_state["carteira_b3"] = list(LISTA_CARTEIRA_PADRAO)
                salvar_estado_supabase()  # <-- ADICIONAR AQUI (Ponto 2)
                executar_varredura_unificada()
                st.rerun()

        if len(st.session_state["carteira_b3"]) > 1:
            tk_remover = st.selectbox(
                "Remover ativo:",
                st.session_state["carteira_b3"],
                key="sel_rem_tk_wl",
            )
            if st.button("🗑️ Remover Selecionado", key="btn_rem_tk_wl", width="stretch"):
                st.session_state["carteira_b3"].remove(tk_remover)
                if st.session_state["ativo_selecionado"] == tk_remover:
                    st.session_state["ativo_selecionado"] = list(st.session_state["carteira_b3"]).pop(0)
                salvar_estado_supabase()  # <-- ADICIONAR AQUI (Ponto 3)
                executar_varredura_unificada()
                st.rerun()






    # Status da API de Cotações (Brapi vs. Fallback Yahoo Finance)
    df_sc_status = st.session_state.get("df_scanner", pd.DataFrame())
    if not df_sc_status.empty and "Fonte" in df_sc_status.columns:
        total_sc = len(df_sc_status)
        qtd_yf = int((df_sc_status["Fonte"] == "Yahoo Finance").sum())
        motivo_fb = str(st.session_state.get("motivo_fallback_brapi", "")).lower()
        erros_sc_txt = (" ".join(st.session_state.get("erros_scanner", [])) + " " + motivo_fb).lower()
        limite_atingido = any(p in erros_sc_txt for p in ["429", "limit", "quota", "plan", "exceeded"])

        if qtd_yf == 0:
            cor_borda, cor_bg, cor_txt = "rgba(38, 166, 154, 0.35)", "rgba(38, 166, 154, 0.08)", "#80CBC4"
            texto_status = "📡 API: <b>Brapi Ativa</b> (100%)"
        elif qtd_yf == total_sc:
            cor_borda, cor_bg, cor_txt = "rgba(255, 167, 38, 0.40)", "rgba(255, 167, 38, 0.10)", "#FFB74D"
            motivo_txt = "Limite Brapi atingido" if limite_atingido else "Brapi indisponível"
            texto_status = f"⚡ Fallback Yahoo: <b>{motivo_txt}</b>"
        else:
            cor_borda, cor_bg, cor_txt = "rgba(77, 166, 255, 0.35)", "rgba(77, 166, 255, 0.08)", "#90CAF9"
            texto_status = f"📡 API: <b>{total_sc - qtd_yf} Brapi</b> • <b>{qtd_yf} Yahoo</b>"

        st.markdown(
            f'<div style="border: 1px solid {cor_borda}; background: {cor_bg}; color: {cor_txt}; '
            f'border-radius: 0.5rem; padding: 0.48rem 0.75rem; font-size: 0.85rem; line-height: 1.4; '
            f'display: flex; align-items: center; gap: 6px; margin-top: 2px; margin-bottom: 18px;">'
            f'{texto_status}'
            f'</div>',
            unsafe_allow_html=True,
        )


        






    # Painel de Exportação e Importação de Backup (.json) na Sidebar
    # 1. Bloco focado apenas na conexão em tempo real com o Supabase (status visível no título)
    conectado_supa = bool(SUPABASE_URL and SUPABASE_KEY)
    titulo_supa = "☁️ Supabase: 🟢 Conectado" if conectado_supa else "☁️ Supabase: 🟡 Offline"

    with st.expander(titulo_supa, expanded=False):
        st.caption(
            "Sincronização automática ativa (Watchlist, Alertas e Puts)."
            if conectado_supa
            else "Chaves não configuradas no secrets.toml (salvando apenas nesta sessão)."
        )

        if st.button("🔄 Recarregar da Nuvem", key="btn_reload_supa", width="stretch"):
            st.session_state.pop("supabase_carregado", None)
            st.rerun()




    # 2. Bloco isolado para exportação e restauração manual via arquivo
    with st.expander("💾 Backup Local (.JSON)", expanded=False):
        pacote_export = {
            "carteira_b3": st.session_state["carteira_b3"],
            "cfg_alertas": st.session_state["cfg_alertas"],
            "alertas_preco": st.session_state["alertas_preco"],
            "puts_vendidas": st.session_state["puts_vendidas"],
            "acoes_carteira": st.session_state["acoes_carteira"],
            "ideias_app": st.session_state["ideias_app"],
        }
        json_backup = json.dumps(pacote_export, indent=2, ensure_ascii=False).encode("utf-8")
        st.download_button(
            label="📥 Exportar Backup (.JSON)",
            data=json_backup,
            file_name=f"backup_b3_{datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y%m%d_%H%M')}.json",
            mime="application/json",
            width="stretch",
        )

        arquivo_imp = st.file_uploader("Restaurar / Importar (.JSON):", type=["json"], key="up_json_supa")
        if arquivo_imp is not None:
            if st.button("📤 Aplicar Arquivo Importado", key="btn_apply_json", width="stretch"):
                try:
                    conteudo_imp = json.loads(arquivo_imp.read().decode("utf-8"))
                    if isinstance(conteudo_imp, dict):
                        if conteudo_imp.get("carteira_b3"):
                            st.session_state["carteira_b3"] = conteudo_imp["carteira_b3"]
                        if conteudo_imp.get("cfg_alertas"):
                            st.session_state["cfg_alertas"] = conteudo_imp["cfg_alertas"]
                        if "alertas_preco" in conteudo_imp:
                            st.session_state["alertas_preco"] = conteudo_imp["alertas_preco"]
                        if "puts_vendidas" in conteudo_imp:
                            st.session_state["puts_vendidas"] = conteudo_imp["puts_vendidas"]
                        if "acoes_carteira" in conteudo_imp:
                            st.session_state["acoes_carteira"] = conteudo_imp["acoes_carteira"]
                        if "ideias_app" in conteudo_imp:
                            st.session_state["ideias_app"] = conteudo_imp["ideias_app"]
                        salvar_estado_supabase()
                        executar_varredura_unificada()
                        st.rerun()
                except Exception as err_imp:
                    st.error(f"Arquivo inválido: {err_imp}")











# ==============================================================================





aba_grafico, aba_scanner, multi_graficos, aba_mercado, aba_noticias, aba_alertas, aba_opcoes, aba_carteira, aba_fundamentos, aba_ideias, aba_guia = st.tabs([
    "📈 GRÁFICO",
    "🔍 SCANNER",
    "🗂️ MULTI-GRÁFICOS",
    "🌐 MERCADO",
    "📰 NOTÍCIAS",
    "🔔 ALERTAS",
    "🎯 OPÇÕES",
    "💼 CARTEIRA",
    "🏛️ FUNDAMENTOS",
    "💡 IDEIAS",
    "ℹ️ CRITÉRIOS",
])







# Reseta a rolagem para o topo sempre que o usuário clicar em uma aba
components.html(
    """
    <script>
        const doc = window.parent.document;
        const abas = doc.querySelectorAll('div[data-testid="stTabs"] [role="tab"]');
        abas.forEach(aba => {
            if (!aba.dataset.scrollBound) {
                aba.dataset.scrollBound = "true";
                aba.addEventListener('click', () => {
                    const containers = [
                        doc.querySelector('[data-testid="stAppViewContainer"]'),
                        doc.querySelector('[data-testid="stMain"]'),
                        doc.documentElement,
                        doc.body
                    ];
                    containers.forEach(el => {
                        if (el) el.scrollTo({ top: 0, behavior: 'instant' });
                    });
                });
            }
        });
    </script>
    """,
    height=0,
)










#########################################################################################################


with aba_grafico:
    ativo = st.session_state["ativo_selecionado"]

    # Barra única e compacta de controles (Timeframe, Período, Médias Móveis e Puts)
    c_tf, c_per, c_med, c_put = st.columns([1.0, 1.05, 1.45, 0.85])
    with c_tf:
        mapa_timeframe = {"Diário (1D)": "1d", "Semanal (1S)": "1wk"}
        tf_label = st.radio("Timeframe", list(mapa_timeframe.keys()), horizontal=True)
        intervalo = mapa_timeframe[tf_label]

    with c_per:
        opcoes_periodo = ["3mo", "1y", "2y", "5y"]
        periodo = st.radio("Período Histórico", opcoes_periodo, index=0, horizontal=True)

    with c_med:
        par_medias = st.radio(
            "Médias Móveis:",
            ["EMA 17 / 72", "EMA 9 / 21", "Ambas (9, 17, 21 e 72)"],
            horizontal=True,
        )

    with c_put:
        st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
        mostrar_puts_graf = st.checkbox("🎯 Mostrar Puts", value=True, key="chk_mostrar_puts_graf")


    df, erro_api = carregar_dados_brapi(ativo, periodo, intervalo, token_brapi)


    if par_medias == "EMA 17 / 72":
        legenda_emas_html = (
            '<span style="color:#29B6F6; font-weight:600;">━ EMA 17</span> &nbsp;&nbsp; '
            '<span style="color:#FF6D00; font-weight:600;">━ EMA 72</span>'
        )
    elif par_medias == "EMA 9 / 21":
        legenda_emas_html = (
            '<span style="color:#00E676; font-weight:600;">━ EMA 9</span> &nbsp;&nbsp; '
            '<span style="color:#FFD54F; font-weight:600;">━ EMA 21</span>'
        )
    else:
        legenda_emas_html = (
            '<span style="color:#00E676; font-weight:600;">━ EMA 9</span> &nbsp; '
            '<span style="color:#FFD54F; font-weight:600;">━ EMA 21</span> &nbsp; '
            '<span style="color:#29B6F6; font-weight:600;">━ EMA 17</span> &nbsp; '
            '<span style="color:#FF6D00; font-weight:600;">━ EMA 72</span>'
        )





    fonte_graf = df.attrs.get("fonte", "Brapi") if not df.empty else "Brapi"
    badge_fonte_graf = (
        '<span style="background: rgba(171, 71, 188, 0.16); border: 1px solid #AB47BC; color: #CE93D8; '
        'padding: 2px 8px; border-radius: 10px; font-size: 0.75rem; font-weight: 600;">⚡ Yahoo Finance (Fallback)</span>'
        if fonte_graf == "Yahoo Finance"
        else '<span style="background: rgba(38, 166, 154, 0.15); border: 1px solid #26A69A; color: #80CBC4; '
        'padding: 2px 8px; border-radius: 10px; font-size: 0.75rem; font-weight: 600;">🟢 Brapi API</span>'
    )

    # Título compacto com hierarquia visual + Logo oficial da empresa
    logo_grafico = mapa_logos.get(ativo, "")
    img_grafico_html = (
        f'<img src="{logo_grafico}" width="34" height="34" '
        f'style="border-radius: 5px; object-fit: cover; background: #1E222D; border: 1px solid #2A2E39;">'
        if logo_grafico
        else ""
    )

    # 👇 SUBSTITUA O st.markdown LOGO ABAIXO POR ESTE (SEM ESPAÇOS À ESQUERDA NAS TAGS)
    st.markdown(
        f'<div style="margin: 2px 0 10px 0; display: flex; align-items: center; gap: 12px;">'
        f'{img_grafico_html}'
        f'<div style="display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap;">'
        f'<span style="font-size: 1.85rem; font-weight: 700; color: #FAFAFA;">{ativo}</span>'
        f'<span style="font-size: 1.05rem; font-weight: 500; color: #8A93A6;">{tf_label} &nbsp;•&nbsp; ({len(df)} pregões)</span>'
        f'{badge_fonte_graf}'
        f'</div>'
        f'</div>',
        unsafe_allow_html=True,
    )







    if df.empty:
        st.error(
            f"Não foi possível carregar **{ativo}**: {erro_api}. "
            "Verifique se o seu Token está preenchido na barra lateral e se o período está em **1mo** ou **3mo**."
        )
        st.stop()

    ultimo = df.iloc[-1]
    penultimo = df.iloc[-2] if len(df) > 1 else ultimo

    preco_atual = float(ultimo["close"])
    preco_anterior = float(penultimo["close"])
    variacao_pct = ((preco_atual - preco_anterior) / preco_anterior) * 100

    rsi_atual = float(ultimo["RSI"])
    rsi_anterior = float(penultimo["RSI"])
    delta_rsi = rsi_atual - rsi_anterior

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric(label=f"Fechamento ({ultimo['time']})", value=f"R$ {preco_atual:.2f}", border=True)
    with col2:
        diff_reais = preco_atual - preco_anterior
        sinal_r = "+" if diff_reais >= 0 else "-"
        st.metric(
            label="Variação Percentual",
            value=f"{variacao_pct:+.2f}%",
            delta=f"{sinal_r}R$ {abs(diff_reais):.2f}",
            border=True,
        )
    with col3:
        st.metric(label="RSI (14)", value=f"{rsi_atual:.2f}", delta=f"{delta_rsi:+.2f} pts", delta_color="off", border=True)
    with col4:
        with st.container(border=True):
            st.caption("Condição RSI")
            if rsi_atual >= 70:
                st.markdown("#### :red[Sobrecompra (≥ 70)]")
            elif rsi_atual <= 30:
                st.markdown("#### :green[Sobrevenda (≤ 30)]")
            else:
                st.markdown("#### :gray[Zona Neutra]")


  # Pequeno respiro entre os cards superiores e o gráfico
    st.markdown('<div style="margin-top: 10px;"></div>', unsafe_allow_html=True)  


    # Agrega OHLC real (open=first, high=max, low=min, close=last) para enquadrar 2y e 5y sem distorcer máximas/mínimas
    passo_visual = 1
    if intervalo == "1d" and len(df) > 300:
        passo_visual = max(2, round(len(df) / 250))

    if passo_visual > 1:
        grupos = df.index // passo_visual
        df_plot = (
            df.groupby(grupos, as_index=False)
            .agg({
                "time": "last",
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "EMA_17": "last",
                "EMA_72": "last",
                "EMA_9": "last",
                "EMA_21": "last",
                "RSI": "last",
            })
        )
    else:
        df_plot = df.copy()



    candles = [
        {"time": r["time"], "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"])}
        for _, r in df_plot.iterrows()
    ]

    # 1 dia útil futuro para dar respiro de 1 pregão à direita sem distorcer o Candlestick
    data_respiro = []
    if candles:
        dt_ult_graf = datetime.strptime(candles[-1]["time"], "%Y-%m-%d").date()
        passo_dias = 7 if intervalo == "1wk" else 1
        while not data_respiro:
            dt_ult_graf += timedelta(days=passo_dias)
            if dt_ult_graf.weekday() < 5:
                data_respiro.append({"time": dt_ult_graf.strftime("%Y-%m-%d")})

    series_principal = [
        {"type": "Candlestick", "data": candles, "options": {"upColor": "#26A69A", "downColor": "#EF5350", "borderVisible": False, "wickUpColor": "#26A69A", "wickDownColor": "#EF5350"}},
        {"type": "Line", "data": data_respiro, "options": {"color": "rgba(0,0,0,0)", "priceLineVisible": False, "lastValueVisible": False, "crosshairMarkerVisible": False}},
    ]




    if par_medias in ["EMA 17 / 72", "Ambas (9, 17, 21 e 72)"]:
        ema_17_data = [{"time": r["time"], "value": float(r["EMA_17"])} for _, r in df_plot.dropna(subset=["EMA_17"]).iterrows()]
        ema_72_data = [{"time": r["time"], "value": float(r["EMA_72"])} for _, r in df_plot.dropna(subset=["EMA_72"]).iterrows()]
        series_principal.extend([
            {"type": "Line", "data": ema_17_data, "options": {"color": "#29B6F6", "lineWidth": 1, "priceLineVisible": False, "lastValueVisible": False}},
            {"type": "Line", "data": ema_72_data, "options": {"color": "#FF6D00", "lineWidth": 1, "priceLineVisible": False, "lastValueVisible": False}},
        ])

    if par_medias in ["EMA 9 / 21", "Ambas (9, 17, 21 e 72)"]:
        ema_9_data = [{"time": r["time"], "value": float(r["EMA_9"])} for _, r in df_plot.dropna(subset=["EMA_9"]).iterrows()]
        ema_21_data = [{"time": r["time"], "value": float(r["EMA_21"])} for _, r in df_plot.dropna(subset=["EMA_21"]).iterrows()]
        series_principal.extend([
            {"type": "Line", "data": ema_9_data, "options": {"color": "#00E676", "lineWidth": 1, "priceLineVisible": False, "lastValueVisible": False}},
            {"type": "Line", "data": ema_21_data, "options": {"color": "#FFD54F", "lineWidth": 1, "priceLineVisible": False, "lastValueVisible": False}},
        ])











    # --- SOBREPOSIÇÃO DAS PUTS VENDIDAS EM ANDAMENTO DO ATIVO SELECIONADO ---
    puts_do_ativo = [
        p for p in st.session_state.get("puts_vendidas", [])
        if p.get("Ativo") == ativo
    ]

    if mostrar_puts_graf and puts_do_ativo and not df_plot.empty:
        tempos_graf = df_plot["time"].tolist()
        # Define o índice central (ou ligeiramente à esquerda do meio) para ancorar o texto sem tocar nos candles recentes
        idx_centro = max(0, min(len(tempos_graf) - 1, int(len(tempos_graf) * 0.42)))
        tempo_ancora = tempos_graf[idx_centro]

        for p_graf in puts_do_ativo:
            strike_g = float(p_graf["Strike"])
            premio_g = float(p_graf["Premio_Rec"])
            breakeven_g = round(strike_g - premio_g, 2)
            cod_g = p_graf.get("Codigo", "PUT")
            venc_g = datetime.strptime(p_graf["Vencimento"], "%Y-%m-%d").strftime("%d/%m")

            linha_strike = [{"time": t, "value": strike_g} for t in tempos_graf]
            linha_be = [{"time": t, "value": breakeven_g} for t in tempos_graf]

            series_principal.extend([
                {
                    "type": "Line",
                    "data": linha_strike,
                    "options": {
                        "color": "#FFA726",
                        "lineWidth": 2,
                        "lineStyle": 2,  # Tracejada (Strike)
                        "priceLineVisible": False,
                        "lastValueVisible": True,
                        "crosshairMarkerVisible": False,
                    },
                    "markers": [
                        {
                            "time": tempo_ancora,
                            "position": "aboveBar",
                            "color": "#FFA726",
                            "shape": "circle",
                            "size": 0.4,
                            "text": f"st {cod_g} ({venc_g})",
                        }
                    ],
                },
                {
                    "type": "Line",
                    "data": linha_be,
                    "options": {
                        "color": "#00E5FF",
                        "lineWidth": 1,
                        "lineStyle": 3,  # Pontilhada (Breakeven)
                        "priceLineVisible": False,
                        "lastValueVisible": True,
                        "crosshairMarkerVisible": False,
                    },
                    "markers": [
                        {
                            "time": tempo_ancora,
                            "position": "belowBar",
                            "color": "#00E5FF",
                            "shape": "circle",
                            "size": 0.4,
                            "text": f"be {cod_g}",
                        }
                    ],
                },
            ])





    df_rsi = df_plot.dropna(subset=["RSI"])
    rsi_data = [{"time": r["time"], "value": float(r["RSI"])} for _, r in df_rsi.iterrows()]
    rsi_data.extend(data_respiro)  
    
    linha_70 = [{"time": r["time"], "value": 70.0} for _, r in df_rsi.iterrows()]
    linha_30 = [{"time": r["time"], "value": 30.0} for _, r in df_rsi.iterrows()]





    layout_base = {
        "layout": {"background": {"color": "#131722"}, "textColor": "#D1D4DC"},
        "grid": {"vertLines": {"color": "rgba(42, 46, 57, 0.5)"}, "horzLines": {"color": "rgba(42, 46, 57, 0.5)"}},
        "handleScroll": {"mouseWheel": False}, "handleScale": {"mouseWheel": False},
        "timeScale": {"rightOffset": 1,}, # desloca candles 1 pregoes para a esquerda
        }


    st.markdown(
        f'<div style="text-align: right; font-size: 0.82rem; margin-bottom: 4px;">{legenda_emas_html}</div>',
        unsafe_allow_html=True,
    )


    st.markdown(
        f"""
        <style>
            div[class*="st-key-box_graf_principal_"] {{
                position: relative;
            }}
            div[class*="st-key-box_graf_principal_"]::after {{
                content: "{ativo}";
                position: absolute;
                top: 38%;
                left: 48%;
                transform: translate(-50%, -50%);
                font-size: 5.5rem;
                font-weight: 800;
                letter-spacing: 0.08em;
                color: rgba(255, 255, 255, 0.06);
                pointer-events: none;
                user-select: none;
                z-index: 10;
            }}
        </style>
        """,
        unsafe_allow_html=True,
    )

    with st.container(key=f"box_graf_principal_{ativo}"):
        lightweight_charts_v5_component(
            name=f"brapi_{ativo}_{intervalo}_{periodo}_{par_medias}_{mostrar_puts_graf}_{len(puts_do_ativo)}",
            charts=[
                {
                    "chart": layout_base,
                    "height": 525,
                    "series": series_principal,
                },
                {
                    "chart": layout_base,
                    "height": 180,
                    "series": [
                        {"type": "Line", "data": rsi_data, "options": {"color": "#AB47BC", "lineWidth": 2, "title": "RSI (14)"}},
                        {"type": "Line", "data": linha_70, "options": {"color": "#EF5350", "lineWidth": 1, "lineStyle": 2, "priceLineVisible": False, "lastValueVisible": True, "crosshairMarkerVisible": False, "title": "70"}},
                        {"type": "Line", "data": linha_30, "options": {"color": "#26A69A", "lineWidth": 1, "lineStyle": 2, "priceLineVisible": False, "lastValueVisible": True, "crosshairMarkerVisible": False, "title": "30"}},
                    ],
                },
            ],
            height=705,
        )






#########################################################################################################


with aba_scanner:
    st.title("Scanner de RSI (14) - Diário (1D)")
    st.caption(f"Exibe os **{len(LISTA_CARTEIRA_B3)} ativos** da carteira em **3mo** (timeframe **1d**). Para atualizar os dados, use o botão na barra lateral.")

    filtro_condicao = st.radio(
        "Filtrar por Condição:",
        [
            "Todos",
            "Sobrevenda (≤ 30)",
            "Sobrecompra (≥ 70)",
            "Cruzamento EMA 9/21",
            "Cruzamento EMA 17/72",
            "Volume Alto (≥ 150%)",
        ],
        horizontal=True,
    )

    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        df_res = st.session_state["df_scanner"].copy()

        if filtro_condicao == "Sobrevenda (≤ 30)":
            df_res = df_res[df_res["RSI (14)"] <= 30]
        elif filtro_condicao == "Sobrecompra (≥ 70)":
            df_res = df_res[df_res["RSI (14)"] >= 70]
        elif filtro_condicao == "Cruzamento EMA 9/21":
            df_res = df_res[df_res["EMA 9/21 (3D)"] != "➖ Sem cruzamento"]
        elif filtro_condicao == "Cruzamento EMA 17/72":
            df_res = df_res[df_res["EMA 17/72 (3D)"] != "➖ Sem cruzamento"]
        elif filtro_condicao == "Volume Alto (≥ 150%)":
            df_res = df_res[df_res["Vol. vs MM20"].str.contains("🔥")]

        df_res = df_res.sort_values("RSI (14)", ascending=True).reset_index(drop=True)

        total_sv = len(st.session_state["df_scanner"][st.session_state["df_scanner"]["RSI (14)"] <= 30])
        total_sc = len(st.session_state["df_scanner"][st.session_state["df_scanner"]["RSI (14)"] >= 70])

        c1, c2, c3 = st.columns(3)
        c1.metric("Ativos Escaneados", len(st.session_state["df_scanner"]), border=True)
        c2.metric("Em Sobrevenda (≤ 30)", total_sv, border=True)
        c3.metric("Em Sobrecompra (≥ 70)", total_sc, border=True)

        if df_res.empty:
            st.info(f"Nenhum ativo encontrado com o filtro **{filtro_condicao}**.")
        else:


            st.dataframe(
                df_res,
                width="stretch",
                hide_index=True,
                column_order=[
                    "Logo",
                    "Ativo",
                    "RSI (14)",
                    "Condição",
                    "EMA 9/21 (3D)",
                    "EMA 17/72 (3D)",
                    "Vol. vs MM20",
                    "Fonte",
                    "Data",
                    "Variação (%)",
                    "Fechamento (R$)",
                ],
                column_config={
                    "Logo": st.column_config.ImageColumn("", width="small"),
                    "Fechamento (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                    "Variação (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                    "RSI (14)": st.column_config.ProgressColumn(format="%.2f", min_value=0, max_value=100),
                },
            )



            csv_scanner = df_res.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
            st.download_button(
                label="📥 Baixar Scanner em CSV (Excel)",
                data=csv_scanner,
                file_name=f"scanner_b3_{datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y%m%d_%H%M')}.csv",
                mime="text/csv",
            )

        if st.session_state.get("erros_scanner"):
            with st.expander(f"Ver ativos com aviso ({len(st.session_state['erros_scanner'])})"):
                for msg_e in st.session_state["erros_scanner"]:
                    st.write(f"• {msg_e}")
    else:
        st.info("Nenhum dado carregado no momento. Clique em **🔄 Atualizar Cotações** na barra lateral.")
        erros_iniciais = st.session_state.get("erros_scanner", [])
        if erros_iniciais:
            st.error(f"**Motivo informado pela API:** {erros_iniciais[0]}")


#########################################################################################################


with multi_graficos:
    st.title("Visão Geral - 3 Meses (Diário)")
    st.caption(f"Exibe os **{len(LISTA_CARTEIRA_B3)} ativos** em **3mo** (timeframe **1d**) com variação diária e IFR (14). Para atualizar os dados, use o botão na barra lateral.")

    col_filt_sub, col_ord_sub, col_put_sub = st.columns([1.4, 1.5, 0.75])
    with col_filt_sub:
        filtro_ifr_grade = st.radio(
            "Filtrar gráficos por IFR:",
            ["Todos", "Sobrevenda (≤ 30)", "Sobrecompra (≥ 70)", "Extremos (≤ 30 ou ≥ 70)"],
            horizontal=True,
        )
    with col_ord_sub:
        ordenacao_sub = st.radio(
            "Ordenar grade por:",
            ["Alfabética (A-Z)", "Maior Alta (Dia)", "Maior Queda (Dia)", "Menor IFR (Sobrevenda)"],
            horizontal=True,
        )
    with col_put_sub:
        st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
        mostrar_puts_sub = st.checkbox("🎯 Mostrar Puts", value=True, key="chk_mostrar_puts_sub")


    if "dados_grade_3m" in st.session_state and st.session_state["dados_grade_3m"]:
        lista_exibicao = list(st.session_state["dados_grade_3m"])

        if ordenacao_sub == "Maior Alta (Dia)":
            lista_exibicao.sort(key=lambda x: x["var_diaria"], reverse=True)
        elif ordenacao_sub == "Maior Queda (Dia)":
            lista_exibicao.sort(key=lambda x: x["var_diaria"] if x["candles"] else 9999.0)
        elif ordenacao_sub == "Menor IFR (Sobrevenda)":
            lista_exibicao.sort(key=lambda x: x["rsi"])

        layout_subplot = {
            "layout": {"background": {"color": "#131722"}, "textColor": "#D1D4DC"},
            "grid": {
                "vertLines": {"color": "rgba(42, 46, 57, 0.5)"},
                "horzLines": {"color": "rgba(42, 46, 57, 0.5)"},
            },
            "timeScale": {
                "barSpacing": 4,       # Deixa os candles mais finos para caber os 3 meses (~63 pregões)
                "rightOffset": 2,      # Pequena margem à direita do último candle
                "fixLeftEdge": True,   # Trava a borda esquerda no início dos 3 meses
                "fixRightEdge": True,  # Trava a borda direita no último pregão
            },
            "handleScroll": {"mouseWheel": False}, "handleScale": {"mouseWheel": False}
        }

        # Aplica o filtro rápido de IFR na grade visual
        if filtro_ifr_grade == "Sobrevenda (≤ 30)":
            lista_exibicao = [x for x in lista_exibicao if x["candles"] and x["rsi"] <= 30]
        elif filtro_ifr_grade == "Sobrecompra (≥ 70)":
            lista_exibicao = [x for x in lista_exibicao if x["candles"] and x["rsi"] >= 70]
        elif filtro_ifr_grade == "Extremos (≤ 30 ou ≥ 70)":
            lista_exibicao = [x for x in lista_exibicao if x["candles"] and (x["rsi"] <= 30 or x["rsi"] >= 70)]

        if not lista_exibicao:
            st.info(f"Nenhum ativo encontrado com o filtro **{filtro_ifr_grade}** no momento.")


        # Gera CSS usando a classe exata (.st-key-box_sub_TICKER) que o Streamlit cria automaticamente
        # Gera marca d'água tipográfica com o código do ativo no centro de cada gráfico (estilo TradingView)
        regras_css_sub = [
            """
            div[class*="st-key-box_sub_"] {
                position: relative;
            }
            div[class*="st-key-box_sub_"]::after {
                position: absolute;
                top: 56%;
                left: 50%;
                transform: translate(-50%, -50%);
                font-size: 2.35rem;
                font-weight: 800;
                letter-spacing: 0.06em;
                color: rgba(255, 255, 255, 0.08);
                pointer-events: none;
                user-select: none;
                z-index: 10;
            }
            """
        ]
        for item_g in lista_exibicao:
            tk_g = item_g["ativo"]
            if item_g["candles"]:
                regras_css_sub.append(
                    f'.st-key-box_sub_{tk_g}::after {{ content: "{tk_g}"; }}'
                )

        st.markdown(f"<style>{''.join(regras_css_sub)}</style>", unsafe_allow_html=True)


        num_colunas = 3
        for i in range(0, len(lista_exibicao), num_colunas):
            cols = st.columns(num_colunas)
            for j in range(num_colunas):
                if i + j < len(lista_exibicao):
                    item = lista_exibicao[i + j]
                    ticker_atual = item["ativo"]

                    with cols[j]:
                        with st.container(key=f"box_sub_{ticker_atual}"):
                            if item["candles"]:
                                var = item["var_diaria"]
                                rsi = item["rsi"]

                                cor_var_hex = "#26A69A" if var >= 0 else "#EF5350"

                                # Destaca o IFR se estiver em sobrecompra (>=70) ou sobrevenda (<=30)
                                if rsi >= 70:
                                    cor_ifr_hex = "#EF5350"
                                elif rsi <= 30:
                                    cor_ifr_hex = "#26A69A"
                                else:
                                    cor_ifr_hex = "#D1D4DC"





                                url_logo_sub = mapa_logos.get(ticker_atual, "")
                                img_sub_html = (
                                    f'<img src="{url_logo_sub}" width="18" height="18" '
                                    f'style="border-radius: 3px; object-fit: contain; flex-shrink: 0;">'
                                    if url_logo_sub
                                    else ""
                                )

                                # 👇 COLE AQUI O BADGE DO YAHOO FINANCE
                                badge_sub_yf = (
                                    '<span title="Alimentado via Fallback Yahoo Finance" '
                                    'style="font-size: 0.72rem; color: #CE93D8; font-weight: 600;">⚡YF</span>'
                                    if item.get("Fonte") == "Yahoo Finance"
                                    else ""
                                )

                                st.markdown(
                                    f"""
                                    <div style="display: flex; align-items: center; gap: 6px; font-size: 0.92rem; margin-bottom: 4px; flex-wrap: wrap;">
                                        {img_sub_html}
                                        <span style="font-weight: 700; color: #FAFAFA;">{ticker_atual}</span>
                                        <span style="color: #6C7386;">|</span>
                                        <span style="color: #E2E8F0;">R$ {item['preco_fim']:.2f}</span>
                                        <span style="font-weight: 700; color: {cor_var_hex};">({var:+.2f}%)</span>
                                        <span style="color: #6C7386;">|</span>
                                        <span style="font-weight: 600; color: {cor_ifr_hex};">IFR: {rsi:.1f}</span>
                                        {badge_sub_yf}
                                    </div>
                                    """,
                                    unsafe_allow_html=True,
                                )






                                series_sub = [
                                    {
                                        "type": "Candlestick",
                                        "data": item["candles"],
                                        "options": {
                                            "upColor": "#26A69A",
                                            "downColor": "#EF5350",
                                            "borderVisible": False,
                                            "wickUpColor": "#26A69A",
                                            "wickDownColor": "#EF5350",
                                        },
                                    },
                                ]

                                puts_sub_ativo = [
                                    p for p in st.session_state.get("puts_vendidas", [])
                                    if p.get("Ativo") == ticker_atual
                                ]

                                if mostrar_puts_sub and puts_sub_ativo:
                                    tempos_sub = [c["time"] for c in item["candles"]]
                                    idx_centro_sub = max(0, min(len(tempos_sub) - 1, int(len(tempos_sub) * 0.42)))
                                    tempo_ancora_sub = tempos_sub[idx_centro_sub]

                                    for p_sub in puts_sub_ativo:
                                        strike_s = float(p_sub["Strike"])
                                        breakeven_s = round(strike_s - float(p_sub["Premio_Rec"]), 2)
                                        cod_s = p_sub.get("Codigo", "PUT")

                                        series_sub.extend([
                                            {
                                                "type": "Line",
                                                "data": [{"time": t, "value": strike_s} for t in tempos_sub],
                                                "options": {
                                                    "color": "#FFA726",
                                                    "lineWidth": 1,
                                                    "lineStyle": 2,
                                                    "priceLineVisible": False,
                                                    "lastValueVisible": True,
                                                    "crosshairMarkerVisible": False,
                                                },
                                                "markers": [
                                                    {
                                                        "time": tempo_ancora_sub,
                                                        "position": "aboveBar",
                                                        "color": "#FFA726",
                                                        "shape": "circle",
                                                        "size": 0.3,
                                                        "text": f"st {cod_s}",
                                                    }
                                                ],
                                            },
                                            {
                                                "type": "Line",
                                                "data": [{"time": t, "value": breakeven_s} for t in tempos_sub],
                                                "options": {
                                                    "color": "#00E5FF",
                                                    "lineWidth": 1,
                                                    "lineStyle": 3,
                                                    "priceLineVisible": False,
                                                    "lastValueVisible": True,
                                                    "crosshairMarkerVisible": False,
                                                },
                                                "markers": [
                                                    {
                                                        "time": tempo_ancora_sub,
                                                        "position": "belowBar",
                                                        "color": "#00E5FF",
                                                        "shape": "circle",
                                                        "size": 0.3,
                                                        "text": f"be {cod_s}",
                                                    }
                                                ],
                                            },
                                        ])


                                lightweight_charts_v5_component(
                                    name=f"subplot_3m_{ticker_atual}_{mostrar_puts_sub}_{len(puts_sub_ativo)}",
                                    charts=[
                                        {
                                            "chart": layout_subplot,
                                            "height": 260,
                                            "series": series_sub,
                                        }
                                    ],
                                    height=260,
                                )
                            else:
                                st.markdown(f"**{ticker_atual}**")
                                st.warning(f"Indisponível: {item['erro']}")


    else:
        st.info("Nenhum dado carregado no momento. Clique em **🔄 Atualizar Cotações** na barra lateral.")
        erros_iniciais = st.session_state.get("erros_scanner", [])
        if erros_iniciais:
            st.error(f"**Motivo informado pela API:** {erros_iniciais[0]}")


#########################################################################################################


with aba_mercado:
    st.title("🌐 Indicadores de Mercado & Macroeconomia")
    st.caption("Panorama macroeconômico (Banco Central), câmbio, ouro, juros futuros DI e benchmarks (B3 & EUA).")

    # --- 1. MACRO BRASIL & JUROS FUTUROS DI (BANCO CENTRAL) ---
    st.subheader("🇧🇷 Juros, Inflação & Juro Real (Banco Central)")

    selic_dados = buscar_serie_bcb(432, dias_atras=720)       # Meta Selic (% a.a.)
    cdi_dados = buscar_serie_bcb(4389, dias_atras=720)        # CDI Anualizado (% a.a.)
    ipca_dados = buscar_serie_bcb(433, dias_atras=400)[-12:]  # Últimos 12 meses do IPCA

    selic_val = float(selic_dados[-1]["valor"]) if selic_dados else 0.0
    cdi_val = float(cdi_dados[-1]["valor"]) if cdi_dados else 0.0

    # Cálculo composto do IPCA acumulado nos últimos 12 meses
    ipca_12m = 0.0
    ipca_mes = 0.0
    if ipca_dados:
        ipca_mes = float(ipca_dados[-1]["valor"])
        fator_ipca = 1.0
        for item_ipca in ipca_dados:
            fator_ipca *= 1 + (float(item_ipca["valor"]) / 100.0)
        ipca_12m = (fator_ipca - 1.0) * 100.0

    # Cálculo do Juro Real Ex-Post (Equação de Fisher: CDI descontado do IPCA 12M)
    juro_real = (((1.0 + cdi_val / 100.0) / (1.0 + ipca_12m / 100.0)) - 1.0) * 100.0 if ipca_12m > -100 else 0.0
    spread_simples = cdi_val - ipca_12m

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Taxa Selic Meta", f"{selic_val:.2f}% a.a.", border=True)
    m2.metric("CDI Anualizado", f"{cdi_val:.2f}% a.a.", border=True)
    m3.metric(
        "IPCA (Acum. 12M)",
        f"{ipca_12m:.2f}%",
        delta=f"Último mês: {ipca_mes:+.2f}%",
        delta_color="off",
        border=True,
    )
    m4.metric(
        "Juro Real (CDI − IPCA)",
        f"{juro_real:.2f}% a.a.",
        delta=f"Spread nominal: {spread_simples:+.2f} p.p.",
        delta_color="off",
        border=True,
    )

    st.divider()

    # --- 2. CÂMBIO, OURO & COMMODITIES ---
    st.subheader("💱 Câmbio, Ouro & Commodities")

    cotacoes_fx = buscar_cambio_e_ouro()

    def extrair_fx(chave: str):
        item = cotacoes_fx.get(chave, {})
        bid = float(item.get("bid", 0.0))
        pct = float(item.get("pctChange", 0.0))
        return bid, pct

    usd_val, usd_pct = extrair_fx("USDBRL")
    eur_val, eur_pct = extrair_fx("EURBRL")
    btc_val, btc_pct = extrair_fx("BTCBRL")

    brent_val, brent_pct = extrair_fx("BRENT")
    df_gold11, _ = carregar_dados_brapi("GOLD11", "3mo", "1d", token_brapi)

    def resumo_ativo_b3(df_temp: pd.DataFrame):
        if df_temp.empty or len(df_temp) < 2:
            return 0.0, 0.0
        ult_p = float(df_temp.iloc[-1]["close"])
        ant_p = float(df_temp.iloc[-2]["close"])
        return ult_p, ((ult_p - ant_p) / ant_p) * 100.0

    gold11_val, gold11_pct = resumo_ativo_b3(df_gold11)

    c_fx1, c_fx2, c_fx3, c_fx4, c_fx5 = st.columns(5)
    c_fx1.metric("Dólar (USD/BRL)", f"R$ {usd_val:.2f}", delta=f"{usd_pct:+.2f}%", border=True)
    c_fx2.metric("Euro (EUR/BRL)", f"R$ {eur_val:.2f}", delta=f"{eur_pct:+.2f}%", border=True)
    c_fx3.metric("Ouro B3 (GOLD11)", f"R$ {gold11_val:.2f}", delta=f"{gold11_pct:+.2f}%", border=True)
    c_fx4.metric("Petróleo Brent", f"US$ {brent_val:.2f}", delta=f"{brent_pct:+.2f}%", border=True)
    c_fx5.metric("Bitcoin (BTC/BRL)", f"R$ {btc_val:,.0f}".replace(",", "."), delta=f"{btc_pct:+.2f}%", border=True)


    st.divider()

    # --- 3. GRÁFICOS DE REFERÊNCIA (3 MESES - DIÁRIO) ---
    st.subheader("📊 Benchmarks de Mercado (3 Meses • Diário)")

    benchmarks = [
        ("Ibovespa (BOVA11)", "BOVA11"),
        ("S&P 500 Brasil (IVVB11)", "IVVB11"),
        ("Ouro B3 (GOLD11)", "GOLD11"),
    ]

    layout_bench = {
        "layout": {"background": {"color": "#131722"}, "textColor": "#D1D4DC"},
        "grid": {
            "vertLines": {"color": "rgba(42, 46, 57, 0.5)"},
            "horzLines": {"color": "rgba(42, 46, 57, 0.5)"},
        },
        "timeScale": {
            "barSpacing": 5,
            "rightOffset": 2,
            "fixLeftEdge": True,
            "fixRightEdge": True,
        },
    }

    serie_di_3m = []
    for item_d in cdi_dados:
        try:
            dt_iso = datetime.strptime(item_d["data"], "%d/%m/%Y").strftime("%Y-%m-%d")
            serie_di_3m.append({"time": dt_iso, "value": float(item_d["valor"])})
        except Exception:
            pass

    for idx_b in range(0, 4, 2):
        cols_b = st.columns(2)
        for j_b in range(2):
            pos = idx_b + j_b
            with cols_b[j_b]:
                if pos < len(benchmarks):
                    titulo_b, ticker_b = benchmarks[pos]
                    df_b, err_b = carregar_dados_brapi(ticker_b, "3mo", "1d", token_brapi)
                    if not df_b.empty and len(df_b) >= 2:
                        p_fim, v_dia = resumo_ativo_b3(df_b)
                        rsi_b = float(df_b.iloc[-1]["RSI"])
                        cor_b = "green" if v_dia >= 0 else "red"
                        st.markdown(
                            f"**{titulo_b}** | R$ {p_fim:.2f} :{cor_b}[**({v_dia:+.2f}%)**] | IFR: {rsi_b:.1f}"
                        )
                        candles_b = [
                            {
                                "time": r["time"],
                                "open": float(r["open"]),
                                "high": float(r["high"]),
                                "low": float(r["low"]),
                                "close": float(r["close"]),
                            }
                            for _, r in df_b.iterrows()
                        ]
                        lightweight_charts_v5_component(
                            name=f"bench_3m_{ticker_b}",
                            charts=[
                                {
                                    "chart": layout_bench,
                                    "height": 270,
                                    "series": [
                                        {
                                            "type": "Candlestick",
                                            "data": candles_b,
                                            "options": {
                                                "upColor": "#26A69A",
                                                "downColor": "#EF5350",
                                                "borderVisible": False,
                                                "wickUpColor": "#26A69A",
                                                "wickDownColor": "#EF5350",
                                            },
                                        },
                                    ],
                                }
                            ],
                            height=270,
                        )
                    else:
                        st.warning(f"Não foi possível carregar **{titulo_b}**: {err_b}")
                else:
                    # 4º Quadrante: Histórico da Taxa DI / CDI (Banco Central - Série 4389)
                    if len(serie_di_3m) >= 2:
                        taxa_atual_di = serie_di_3m[-1]["value"]
                        taxa_ant_di = serie_di_3m[-2]["value"]
                        diff_di = taxa_atual_di - taxa_ant_di
                        cor_di = "red" if diff_di > 0 else "green"
                        st.markdown(
                            f"**Taxa DI / CDI (2 Anos • BCB)** | {taxa_atual_di:.2f}% a.a. :{cor_di}[**({diff_di:+.2f} p.p.)**]"
                        )
                        lightweight_charts_v5_component(
                            name="bench_3m_di_360",
                            charts=[
                                {
                                    "chart": layout_bench,
                                    "height": 270,
                                    "series": [
                                        {
                                            "type": "Line",
                                            "data": serie_di_3m,
                                            "options": {
                                                "color": "#FFA726",
                                                "lineWidth": 2,
                                                "title": "DI (% a.a.)",
                                            },
                                        },
                                    ],
                                }
                            ],
                            height=270,
                        )
                    else:
                        st.warning("Histórico da taxa DI indisponível no Banco Central.")





    st.divider()

    # --- 4. MAPA DE CALOR & RANKING DE VARIAÇÃO DIÁRIA ---
    st.subheader("🗺️ Variação Diária da Watchlist B3")

    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        modo_visual_hm = st.radio(
            "Modo de visualização:",
            ["🗺️ Heatmap", "📊 Barras Horizontais", "📶 Colunas Verticais"],
            index=2,
            horizontal=True,
            label_visibility="collapsed",
            key="radio_modo_visual_hm",
        )


        df_hm = st.session_state["df_scanner"][["Ativo", "Fechamento (R$)", "Variação (%)", "RSI (14)"]].copy()

        # Peso proporcional à intensidade da variação diária (%) com piso mínimo para ativos estáveis
        df_hm["peso"] = df_hm["Variação (%)"].abs().clip(lower=0.15)
        df_hm["Variação_Abs"] = df_hm["Variação (%)"].abs()
        df_hm = df_hm.sort_values("Variação (%)", ascending=True).reset_index(drop=True)

        # Paleta oficial de 7 degraus do TradingView (-4.25% a +4.25%)
        escala_tv = alt.Scale(
            domain=[-4.25, -1.75, -0.25, 0.0, 0.25, 1.75, 4.25],
            range=["#B22833", "#7C1E26", "#491E24", "#262932", "#18422C", "#15693B", "#089950"],
            interpolate="rgb",
            clamp=True,
        )

        max_abs_var = max(float(df_hm["Variação_Abs"].max()), 1.0) * 1.15

        if modo_visual_hm == "🗺️ Heatmap":
            # Algoritmo Squarified Treemap em Python puro (gera retângulos x, y, x2, y2 normalizados 0..1000)
            def calcular_treemap_rects(pesos: list[float], largura: float = 1000.0, altura: float = 480.0):
                total = sum(pesos)
                if total <= 0:
                    return []
                areas = [p * (largura * altura) / total for p in pesos]
                rects = []

                def pior_aspecto(linha_areas: list[float], lado_menor: float) -> float:
                    if not linha_areas or lado_menor <= 0:
                        return float("inf")
                    s = sum(linha_areas)
                    s2 = s * s
                    l2 = lado_menor * lado_menor
                    return max((l2 * max(linha_areas)) / s2, s2 / (l2 * min(linha_areas)))

                def empacotar(itens_area: list[float], x: float, y: float, w: float, h: float):
                    if not itens_area:
                        return
                    if len(itens_area) == 1:
                        rects.append((x, y, x + w, y + h))
                        return

                    lado_menor = min(w, h)
                    linha = [itens_area[0]]
                    idx = 1
                    while idx < len(itens_area):
                        cand = linha + [itens_area[idx]]
                        if pior_aspecto(cand, lado_menor) <= pior_aspecto(linha, lado_menor):
                            linha = cand
                            idx += 1
                        else:
                            break

                    soma_linha = sum(linha)
                    if w >= h:
                        larg_col = soma_linha / h if h > 0 else 0
                        cy = y
                        for a in linha:
                            alt_item = a / larg_col if larg_col > 0 else 0
                            rects.append((x, cy, x + larg_col, cy + alt_item))
                            cy += alt_item
                        empacotar(itens_area[idx:], x + larg_col, y, max(0.0, w - larg_col), h)
                    else:
                        alt_lin = soma_linha / w if w > 0 else 0
                        cx = x
                        for a in linha:
                            larg_item = a / alt_lin if alt_lin > 0 else 0
                            rects.append((cx, y, cx + larg_item, y + alt_lin))
                            cx += larg_item
                        empacotar(itens_area[idx:], x, y + alt_lin, w, max(0.0, h - alt_lin))

                empacotar(areas, 0.0, 0.0, largura, altura)
                return rects

            coords = calcular_treemap_rects(df_hm["peso"].tolist(), largura=1000.0, altura=480.0)
            df_hm["x"] = [c[0] for c in coords]
            df_hm["y"] = [c[1] for c in coords]
            df_hm["x2"] = [c[2] for c in coords]
            df_hm["y2"] = [c[3] for c in coords]
            df_hm["cx"] = (df_hm["x"] + df_hm["x2"]) / 2.0
            df_hm["cy"] = (df_hm["y"] + df_hm["y2"]) / 2.0
            df_hm["larg_bloco"] = df_hm["x2"] - df_hm["x"]
            df_hm["alt_bloco"] = df_hm["y2"] - df_hm["y"]

            df_hm["rotulo_var"] = df_hm.apply(
                lambda r: f"{r['Variação (%)']:+.2f}%" if (r["larg_bloco"] >= 55 and r["alt_bloco"] >= 36) else "",
                axis=1,
            )
            df_hm["rotulo_tk"] = df_hm.apply(
                lambda r: r["Ativo"] if (r["larg_bloco"] >= 45 and r["alt_bloco"] >= 22) else "",
                axis=1,
            )

            base_tv = alt.Chart(df_hm).encode(
                tooltip=[
                    alt.Tooltip("Ativo:N", title="Ativo"),
                    alt.Tooltip("Fechamento (R$):Q", title="Cotação (R$)", format=",.2f"),
                    alt.Tooltip("Variação (%):Q", title="Variação Dia (%)", format="+.2f"),
                    alt.Tooltip("RSI (14):Q", title="IFR (14)", format=".1f"),
                ]
            )

            retangulos_tv = base_tv.mark_rect(
                stroke="#131722",
                strokeWidth=2,
                cornerRadius=0,
            ).encode(
                x=alt.X("x:Q", scale=alt.Scale(domain=[0, 1000]), axis=None),
                y=alt.Y("y:Q", scale=alt.Scale(domain=[0, 480], reverse=True), axis=None),
                x2="x2:Q",
                y2="y2:Q",
                color=alt.Color(
                    "Variação (%):Q",
                    scale=escala_tv,
                    legend=alt.Legend(
                        title="Var. %",
                        orient="bottom",
                        direction="horizontal",
                        gradientLength=260,
                        gradientThickness=10,
                    ),
                ),
            )

            df_grandes = df_hm[df_hm["larg_bloco"] >= 115].copy()
            df_medios = df_hm[(df_hm["larg_bloco"] < 115) & (df_hm["larg_bloco"] >= 45)].copy()

            camadas_tv = [retangulos_tv]

            if not df_grandes.empty:
                base_g = alt.Chart(df_grandes).encode(
                    x=alt.X("cx:Q", scale=alt.Scale(domain=[0, 1000]), axis=None),
                    y=alt.Y("cy:Q", scale=alt.Scale(domain=[0, 480], reverse=True), axis=None),
                )
                camadas_tv.append(
                    base_g.mark_text(dy=-9, color="#FFFFFF", fontWeight="bold", fontSize=14).encode(text="rotulo_tk:N")
                )
                camadas_tv.append(
                    base_g.mark_text(dy=10, color="#E2E8F0", fontWeight="normal", fontSize=12).encode(text="rotulo_var:N")
                )

            if not df_medios.empty:
                base_m = alt.Chart(df_medios).encode(
                    x=alt.X("cx:Q", scale=alt.Scale(domain=[0, 1000]), axis=None),
                    y=alt.Y("cy:Q", scale=alt.Scale(domain=[0, 480], reverse=True), axis=None),
                )
                camadas_tv.append(
                    base_m.mark_text(dy=-6, color="#FFFFFF", fontWeight="bold", fontSize=10).encode(text="rotulo_tk:N")
                )
                camadas_tv.append(
                    base_m.mark_text(dy=7, color="#E2E8F0", fontWeight="normal", fontSize=9).encode(text="rotulo_var:N")
                )

            treemap_tv = (
                alt.layer(*camadas_tv)
                .properties(height=480)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(treemap_tv, width="stretch")






        elif modo_visual_hm == "📊 Barras Horizontais":
            altura_barras = max(240, len(df_hm) * 28)
            escala_x_bar_abs = alt.Scale(domain=[0.0, max_abs_var])

            base_bar_abs = alt.Chart(df_hm).encode(
                y=alt.Y(
                    "Ativo:N",
                    sort=df_hm["Ativo"].tolist(),
                    title=None,
                    axis=alt.Axis(labelFontWeight="bold", labelColor="#E2E8F0"),
                ),
                x=alt.X(
                    "Variação_Abs:Q",
                    title="Intensidade da Variação Diária (%)",
                    scale=escala_x_bar_abs,
                ),
                tooltip=[
                    alt.Tooltip("Ativo:N", title="Ativo"),
                    alt.Tooltip("Fechamento (R$):Q", title="Cotação (R$)", format=",.2f"),
                    alt.Tooltip("Variação (%):Q", title="Variação Dia (%)", format="+.2f"),
                    alt.Tooltip("RSI (14):Q", title="IFR (14)", format=".1f"),
                ],
            )

            barras_var_abs = base_bar_abs.mark_bar(
                cornerRadiusTopRight=3,
                cornerRadiusBottomRight=3,
            ).encode(
                color=alt.Color("Variação (%):Q", scale=escala_tv, legend=None)
            )

            rotulos_bar_abs = base_bar_abs.mark_text(
                align="left",
                dx=6,
                color="#E2E8F0",
                fontSize=11,
                fontWeight="bold",
            ).encode(
                text=alt.Text("Variação (%):Q", format="+.2f")
            )

            grafico_barras_hm = (
                alt.layer(barras_var_abs, rotulos_bar_abs)
                .properties(height=altura_barras)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(grafico_barras_hm, width="stretch")

        else:  # 📶 Colunas Verticais
            escala_y_abs = alt.Scale(domain=[0.0, max_abs_var])

            base_col_abs = alt.Chart(df_hm).encode(
                x=alt.X(
                    "Ativo:N",
                    sort=df_hm["Ativo"].tolist(),
                    title=None,
                    axis=alt.Axis(labelAngle=-45, labelFontWeight="bold", labelColor="#E2E8F0"),
                ),
                y=alt.Y(
                    "Variação_Abs:Q",
                    title="Intensidade da Variação (%)",
                    scale=escala_y_abs,
                ),
                tooltip=[
                    alt.Tooltip("Ativo:N", title="Ativo"),
                    alt.Tooltip("Fechamento (R$):Q", title="Cotação (R$)", format=",.2f"),
                    alt.Tooltip("Variação (%):Q", title="Variação Dia (%)", format="+.2f"),
                    alt.Tooltip("RSI (14):Q", title="IFR (14)", format=".1f"),
                ],
            )

            colunas_abs = base_col_abs.mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
                color=alt.Color("Variação (%):Q", scale=escala_tv, legend=None)
            )

            rotulos_col_abs = base_col_abs.mark_text(
                baseline="bottom",
                dy=-5,
                color="#E2E8F0",
                fontSize=11,
                fontWeight="bold",
            ).encode(
                text=alt.Text("Variação (%):Q", format="+.2f")
            )

            grafico_colunas_abs = (
                alt.layer(colunas_abs, rotulos_col_abs)
                .properties(height=340)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(grafico_colunas_abs, width="stretch")
    else:
        st.info("Aguardando leitura da Watchlist para montar o mapa de calor.")







#########################################################################################################


with aba_noticias:
    st.title("📰 Radar de Notícias da Carteira")
    st.caption("Manchetes recentes filtradas por ativo ou panorama geral da B3 (cache de 15 minutos).")

    ativo_not = st.session_state["ativo_selecionado"]

    modo_noticia = st.radio(
        "Escopo das notícias:",
        ["Panorama Ibovespa", "Ativo Selecionado"],
        index=0,
        horizontal=True,
        key="modo_noticia_radio",
    )

    if modo_noticia == "Ativo Selecionado":
        ticker_noticia = ativo_not
        st.caption(f"🔎 Exibindo manchetes recentes de :orange[**{ticker_noticia}**] (últimos 7 dias)")
        termo_busca = f"{ticker_noticia} ações OR B3 when:7d"
    else:
        ticker_noticia = "Ibovespa / Carteira B3"
        termo_busca = "Ibovespa OR B3 OR dólar when:1d"



    lista_noticias = buscar_noticias_rss(termo_busca, limite=12)


    if not lista_noticias:
        st.warning(f"Nenhuma notícia recente encontrada para **{ticker_noticia}** no momento.")
    else:
        for n in lista_noticias:
            st.markdown(
                f"""
                <div style="
                    padding: 8px 4px;
                    border-bottom: 1px solid #2A2E39;
                    line-height: 1.38;
                ">
                    <a class="noticia-titulo" href="{n['link']}" target="_blank">{n['titulo']}</a>
                    <div style="
                        color: #8A93A6;
                        font-size: 0.78rem;
                        margin-top: 3px;
                    ">
                        🗞️ {n['fonte']} &nbsp;•&nbsp; 🕒 {n['data']}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )


#########################################################################################################


with aba_alertas:
    st.title("🔔 Central de Alertas & Gatilhos Técnicos")
    st.caption("Monitoramento automático da carteira B3 e alertas personalizados de preço-alvo.")

    # --- 1. CONFIGURAÇÃO DOS GATILHOS TÉCNICOS ---
    with st.expander("⚙️ Configurar Parâmetros dos Gatilhos Técnicos", expanded=False):
        c_cfg1, c_cfg2, c_cfg3 = st.columns(3)
        with c_cfg1:
            novo_sv = st.number_input(
                "IFR Sobrevenda (≤)",
                min_value=5.0,
                max_value=45.0,
                value=float(st.session_state["cfg_alertas"]["rsi_sobrevenda"]),
                step=1.0,
            )
        with c_cfg2:
            novo_sc = st.number_input(
                "IFR Sobrecompra (≥)",
                min_value=55.0,
                max_value=95.0,
                value=float(st.session_state["cfg_alertas"]["rsi_sobrecompra"]),
                step=1.0,
            )
        with c_cfg3:
            novo_vol = st.number_input(
                "Volume Relativo Mínimo (%)",
                min_value=100.0,
                max_value=500.0,
                value=float(st.session_state["cfg_alertas"]["vol_minimo"]),
                step=10.0,
            )

        c_chk1, c_chk2, c_btn_cfg = st.columns([1.2, 1.2, 1])
        with c_chk1:
            mon_9_21 = st.checkbox(
                "Alertar Cruzamento EMA 9/21 (3D)",
                value=st.session_state["cfg_alertas"]["mon_ema_9_21"],
            )
        with c_chk2:
            mon_17_72 = st.checkbox(
                "Alertar Cruzamento EMA 17/72 (3D)",
                value=st.session_state["cfg_alertas"]["mon_ema_17_72"],
            )
        with c_btn_cfg:
            if st.button("💾 Aplicar Regras", width="stretch"):
                st.session_state["cfg_alertas"] = {
                    "rsi_sobrevenda": novo_sv,
                    "rsi_sobrecompra": novo_sc,
                    "vol_minimo": novo_vol,
                    "mon_ema_9_21": mon_9_21,
                    "mon_ema_17_72": mon_17_72,
                }
                salvar_estado_supabase()  # <-- ADICIONAR AQUI (Ponto 4A)
                st.rerun()

    # --- 2. ALERTAS PERSONALIZADOS DE PREÇO-ALVO ---
    with st.expander("🎯 Criar Alerta de Preço-Alvo (R$)", expanded=False):
        ca1, ca2, ca3, ca4 = st.columns([1.3, 1.1, 1.1, 1])
        with ca1:
            alvo_ativo = st.selectbox("Ativo:", LISTA_CARTEIRA_B3, key="sel_alvo_ativo")
        with ca2:
            alvo_cond = st.selectbox("Condição:", ["≥ (Romper Alta)", "≤ (Cair Abaixo)"], key="sel_alvo_cond")
        with ca3:
            preco_sug = mapa_cotacoes.get(alvo_ativo, (20.0, 0.0))[0]
            alvo_preco = st.number_input("Preço Alvo (R$):", min_value=0.01, value=float(round(preco_sug, 2)), step=0.10)
        with ca4:
            st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
            if st.button("➕ Adicionar Alerta", width="stretch"):
                simbolo_cond = "≥" if "≥" in alvo_cond else "≤"
                st.session_state["alertas_preco"].append({
                    "ativo": alvo_ativo,
                    "condicao": simbolo_cond,
                    "alvo": float(alvo_preco),
                })
                salvar_estado_supabase()  # <-- ADICIONAR AQUI (Ponto 4B)
                st.rerun()



        # Para deixar a lista de alertas de preço cadastrados com cores destacadas
        # 🎯 ATINGIDO! em verde vs. ⏳ Aguardando em laranja
        if st.session_state["alertas_preco"]:
            st.markdown("**Alertas de preço cadastrados:**")
            if "editando_alerta_idx" not in st.session_state:
                st.session_state["editando_alerta_idx"] = None
            if "confirmando_del_alerta_idx" not in st.session_state:
                st.session_state["confirmando_del_alerta_idx"] = None

            for idx_ap, ap in enumerate(st.session_state["alertas_preco"]):
                col_ap_txt, col_ap_edit, col_ap_del = st.columns([3.6, 0.85, 0.95])
                p_atual_ap = mapa_cotacoes.get(ap["ativo"], (0.0, 0.0))[0]
                atingiu = (ap["condicao"] == "≥" and p_atual_ap >= ap["alvo"]) or (ap["condicao"] == "≤" and p_atual_ap <= ap["alvo"])

                cor_cond = "#26A69A" if ap["condicao"] == "≥" else "#EF5350"
                status_html = (
                    "<span style='color: #26A69A; font-weight: 700;'>🎯 ATINGIDO!</span>"
                    if atingiu
                    else "<span style='color: #FFA726; font-weight: 600;'>⏳ Aguardando</span>"
                )

                col_ap_txt.markdown(
                    f"""
                    <div style="padding-top: 6px; font-size: 0.95rem;">
                        • <span style="color: #4DA6FF; font-weight: 700;">{ap['ativo']}</span>
                        <span style="color: {cor_cond}; font-weight: 700;">{ap['condicao']}</span>
                        <span style="color: #FFD54F; font-weight: 700;">R$ {ap['alvo']:.2f}</span>
                        <span style="color: #8A93A6;">(Atual: R$ {p_atual_ap:.2f})</span> — {status_html}
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

                if col_ap_edit.button("✏️ Editar", key=f"edit_ap_{idx_ap}", width="stretch"):
                    st.session_state["editando_alerta_idx"] = (
                        None if st.session_state["editando_alerta_idx"] == idx_ap else idx_ap
                    )
                    st.session_state["confirmando_del_alerta_idx"] = None
                    st.rerun()

                if col_ap_del.button("🗑️ Remover", key=f"del_ap_{idx_ap}", width="stretch"):
                    st.session_state["confirmando_del_alerta_idx"] = (
                        None if st.session_state["confirmando_del_alerta_idx"] == idx_ap else idx_ap
                    )
                    st.session_state["editando_alerta_idx"] = None
                    st.rerun()

                # Painel de confirmação antes de remover o alerta
                if st.session_state["confirmando_del_alerta_idx"] == idx_ap:
                    with st.container(border=True):
                        st.warning(f"Confirma a exclusão do alerta **{ap['ativo']} {ap['condicao']} R$ {ap['alvo']:.2f}**?")
                        ca_del1, ca_del2, _ = st.columns([1.1, 1.0, 2.9])
                        with ca_del1:
                            if st.button("✅ Sim, remover", key=f"conf_del_ap_{idx_ap}", type="primary", width="stretch"):
                                st.session_state["alertas_preco"].pop(idx_ap)
                                st.session_state["confirmando_del_alerta_idx"] = None
                                if st.session_state["editando_alerta_idx"] == idx_ap:
                                    st.session_state["editando_alerta_idx"] = None
                                salvar_estado_supabase()
                                st.toast("Alerta removido.", icon="🗑️")
                                st.rerun()
                        with ca_del2:
                            if st.button("✖️ Cancelar", key=f"canc_del_ap_{idx_ap}", width="stretch"):
                                st.session_state["confirmando_del_alerta_idx"] = None
                                st.rerun()



    st.divider()

    # --- 3. PAINEL DE GATILHOS DISPARADOS NA CARTEIRA ---
    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        df_al = st.session_state["df_scanner"].copy()
        cfg = st.session_state["cfg_alertas"]
        lista_disparos = []

        # Verifica alertas de preço atingidos
        for ap in st.session_state["alertas_preco"]:
            p_agora = mapa_cotacoes.get(ap["ativo"], (None, 0.0))[0]
            if p_agora is not None:
                if (ap["condicao"] == "≥" and p_agora >= ap["alvo"]) or (ap["condicao"] == "≤" and p_agora <= ap["alvo"]):
                    lista_disparos.append({
                        "ativo": ap["ativo"],
                        "tipo": "🎯 Preço-Alvo",
                        "cor": "#FFD54F",
                        "preco": p_agora,
                        "var": mapa_cotacoes[ap["ativo"]][1],
                        "descricao": f"Cotação atual (R$ {p_agora:.2f}) atingiu o alvo {ap['condicao']} R$ {ap['alvo']:.2f}.",
                    })

        # Verifica gatilhos técnicos nos 29 ativos
        for _, r in df_al.iterrows():
            tk = r["Ativo"]
            fech_r = float(r["Fechamento (R$)"])
            var_r = float(r["Variação (%)"])
            rsi_r = float(r["RSI (14)"])
            vol_r = float(str(r["Vol. vs MM20"]).replace("🔥", "").replace("%", "").strip() or 0)

            if rsi_r <= cfg["rsi_sobrevenda"]:
                lista_disparos.append({
                    "ativo": tk,
                    "tipo": "🟢 Sobrevenda (IFR)",
                    "cor": "#26A69A",
                    "preco": fech_r,
                    "var": var_r,
                    "descricao": f"IFR (14) em {rsi_r:.2f} (abaixo do limite de {cfg['rsi_sobrevenda']:.0f}).",
                })
            elif rsi_r >= cfg["rsi_sobrecompra"]:
                lista_disparos.append({
                    "ativo": tk,
                    "tipo": "🔴 Sobrecompra (IFR)",
                    "cor": "#EF5350",
                    "preco": fech_r,
                    "var": var_r,
                    "descricao": f"IFR (14) em {rsi_r:.2f} (acima do limite de {cfg['rsi_sobrecompra']:.0f}).",
                })

            if cfg["mon_ema_9_21"] and r["EMA 9/21 (3D)"] != "➖ Sem cruzamento":
                lista_disparos.append({
                    "ativo": tk,
                    "tipo": "⚡ Cruzamento EMA 9/21",
                    "cor": "#4DA6FF",
                    "preco": fech_r,
                    "var": var_r,
                    "descricao": f"Sinal recente nos últimos 3 pregões: {r['EMA 9/21 (3D)']}.",
                })

            if cfg["mon_ema_17_72"] and r["EMA 17/72 (3D)"] != "➖ Sem cruzamento":
                lista_disparos.append({
                    "ativo": tk,
                    "tipo": "⚡ Cruzamento EMA 17/72",
                    "cor": "#FFA726",
                    "preco": fech_r,
                    "var": var_r,
                    "descricao": f"Sinal recente nos últimos 3 pregões: {r['EMA 17/72 (3D)']}.",
                })

            if vol_r >= cfg["vol_minimo"]:
                lista_disparos.append({
                    "ativo": tk,
                    "tipo": "🔥 Volume Anormal",
                    "cor": "#FF7043",
                    "preco": fech_r,
                    "var": var_r,
                    "descricao": f"Volume financeiro em {vol_r:.0f}% da média de 20 dias (gatilho ≥ {cfg['vol_minimo']:.0f}%).",
                })

        # Resumo no topo da aba
        k1, k2, k3 = st.columns(3)
        k1.metric("Total de Alertas Ativos", len(lista_disparos), border=True)
        k2.metric("Ativos Sinalizados", len({d["ativo"] for d in lista_disparos}), border=True)
        k3.metric("Alertas de Preço-Alvo", len(st.session_state["alertas_preco"]), border=True)

        if not lista_disparos:
            st.info("Nenhum gatilho técnico disparado na carteira com os parâmetros atuais.")
        else:
            filtro_tipo_alerta = st.radio(
                "Filtrar alertas por categoria:",
                ["Todos", "🎯 Preço-Alvo", "🟢 Sobrevenda (IFR)", "🔴 Sobrecompra (IFR)", "⚡ Cruzamento EMA", "🔥 Volume Anormal"],
                horizontal=True,
            )

            for idx_d, d in enumerate(lista_disparos):
                if filtro_tipo_alerta != "Todos" and not d["tipo"].startswith(filtro_tipo_alerta):
                    continue

                with st.container(border=True):
                    c_info, c_acao = st.columns([4.5, 1])
                    with c_info:
                        cor_v = "green" if d["var"] >= 0 else "red"
                        st.markdown(
                            f"**{d['ativo']}** &nbsp;|&nbsp; <span style='color:{d['cor']}; font-weight:600;'>{d['tipo']}</span> "
                            f"&nbsp;|&nbsp; R$ {d['preco']:.2f} :{cor_v}[**({d['var']:+.2f}%)**]",
                            unsafe_allow_html=True,
                        )
                        st.caption(d["descricao"])
                    with c_acao:
                        if st.button("📈 Selecionar", key=f"btn_al_{idx_d}_{d['ativo']}", width="stretch"):
                            st.session_state["ativo_selecionado"] = d["ativo"]
                            st.rerun()
    else:
        st.info("Nenhum dado carregado no momento. Clique em **🔄 Atualizar Cotações** na barra lateral.")


#########################################################################################################











with aba_opcoes:
    st.title("🎯 Bancada de Opções — Venda de Put (B3)")
    st.caption(
        "Simulador determinístico de Venda de Put, cálculo de taxas anualizadas, breakeven, rolagem e gestão de carteira."
    )

    selic_op_dados = buscar_serie_bcb(432, dias_atras=60)
    taxa_selic_anual = (float(selic_op_dados[-1]["valor"]) / 100.0) if selic_op_dados else 0.1325

    # --- SEÇÃO 1: CONTROLES DO ATIVO E VENCIMENTO ---
    with st.container(border=True):
        c_op1, c_op2 = st.columns([1.1, 1.9])

        with c_op1:
            idx_op = (
                LISTA_CARTEIRA_B3.index(st.session_state["ativo_selecionado"])
                if st.session_state["ativo_selecionado"] in LISTA_CARTEIRA_B3
                else 0
            )
            ativo_op = st.selectbox(
                "Ativo-Objeto (B3):",
                LISTA_CARTEIRA_B3,
                index=idx_op,
                key=f"sel_ativo_opcoes_{st.session_state['ativo_selecionado']}",
            )
            if ativo_op != st.session_state["ativo_selecionado"]:
                st.session_state["ativo_selecionado"] = ativo_op
                st.rerun()

        lista_vencs = proximos_vencimentos_b3(4)
        with c_op2:
            rotulos_venc = [v["rotulo"] for v in lista_vencs]
            venc_escolhido_rot = st.selectbox("Vencimento (3ª Sexta-feira B3):", rotulos_venc, index=0)
            venc_info = next(v for v in lista_vencs if v["rotulo"] == venc_escolhido_rot)

        df_op, err_op = carregar_dados_brapi(ativo_op, "3mo", "1d", token_brapi)
        if not df_op.empty and len(df_op) >= 2:
            preco_spot = float(df_op.iloc[-1]["close"])
        else:
            preco_spot = mapa_cotacoes.get(ativo_op, (30.0, 0.0))[0]

    # Cards de Contexto do Ativo-Objeto
    rsi_op_val = float(df_op.iloc[-1]["RSI"]) if (not df_op.empty and "RSI" in df_op.columns) else 50.0
    o1, o2, o3 = st.columns(3)
    o1.metric(f"Cotação {ativo_op}", f"R$ {preco_spot:.2f}", border=True)
    o2.metric("IFR (14) Atual", f"{rsi_op_val:.1f} pts", border=True)
    o3.metric("Taxa Selic (BCB)", f"{taxa_selic_anual * 100:.2f}% a.a.", border=True)

    st.divider()

    # --- SEÇÃO 2: SIMULADOR DE VENDA DE PUT & PAYOFF NO VENCIMENTO ---
    st.subheader("🧮 Simulador de Venda de Put & Payoff no Vencimento")
    st.caption("Informe o código da opção B3, o strike e o prêmio negociado.")

    cod_padrao_sim = f"{ativo_op[:4]}{venc_info['letra']}{int(round(preco_spot * 0.95 * 10))}"

    sp0, sp1, sp2, sp3 = st.columns([1.15, 1.0, 1.0, 1.0])
    with sp0:
        cod_sim = st.text_input(
            "Código da Put (B3):",
            value=cod_padrao_sim,
            key=f"sim_cod_{ativo_op}_{venc_info['letra']}",
        ).strip().upper()
    with sp1:
        k_sim = st.number_input(
            "Strike (R$):",
            min_value=0.01,
            value=float(round(preco_spot * 0.95, 2)),
            step=0.05,
            format="%.2f",
            key=f"sim_k_{ativo_op}",
        )
    with sp2:
        premio_real = st.number_input(
            "Prêmio Recebido (R$ / ação):",
            min_value=0.01,
            value=float(round(max(0.05, preco_spot * 0.025), 2)),
            step=0.01,
            format="%.2f",
            key=f"sim_premio_{ativo_op}_{k_sim}",
        )
    with sp3:
        qtd_opcoes = st.number_input(
            "Quantidade Vendida:",
            min_value=100,
            max_value=100000,
            value=1000,
            step=100,
            key=f"sim_qtd_{ativo_op}",
        )

    credito_total = premio_real * qtd_opcoes
    caixa_garantia = k_sim * qtd_opcoes
    yield_operacao = (premio_real / k_sim) * 100.0
    yield_anual = ((1.0 + premio_real / k_sim) ** (252.0 / venc_info["dias_uteis"]) - 1.0) * 100.0
    pm_exercicio = k_sim - premio_real
    margem_seguranca_k = ((preco_spot - k_sim) / preco_spot) * 100.0 if preco_spot > 0 else 0.0

    r1, r2, r3, r4 = st.columns(4)
    r1.metric(
        "Crédito Líquido Recebido",
        f"R$ {credito_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
        delta=f"Taxa: {yield_operacao:.2f}% ({yield_anual:.1f}% a.a.)",
        border=True,
    )
    r2.metric(
        "Caixa / Garantia p/ Exercício",
        f"R$ {caixa_garantia:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
        delta=f"{qtd_opcoes} ações @ R$ {k_sim:.2f}",
        delta_color="off",
        border=True,
    )
    r3.metric(
        "Breakeven (PM se Exercido)",
        f"R$ {pm_exercicio:.2f}",
        delta=f"{((pm_exercicio - preco_spot) / preco_spot) * 100:+.2f}% abaixo do spot",
        border=True,
    )
    r4.metric(
        "Distância Spot → Strike",
        f"{margem_seguranca_k:+.2f}%",
        delta="Proteção até o exercício" if margem_seguranca_k >= 0 else "Strike acima do spot (ITM)",
        delta_color="off",
        border=True,
    )

    # Gráfico de Payoff no Vencimento (Breakeven, Strike e Spot)
    centro_x = (k_sim + preco_spot) / 2.0
    alcance_x = max(abs(preco_spot - pm_exercicio) * 1.6, preco_spot * 0.12)
    faixa_min = round(max(0.01, centro_x - alcance_x), 2)
    faixa_max = round(centro_x + alcance_x, 2)
    passo_eixo = max(0.05, round((faixa_max - faixa_min) / 80, 2))

    pontos_payoff = []
    p_iter = faixa_min
    while p_iter <= faixa_max:
        lucro_acao = premio_real if p_iter >= k_sim else (premio_real - (k_sim - p_iter))
        pontos_payoff.append({
            "preco": round(p_iter, 2),
            "resultado": round(lucro_acao * qtd_opcoes, 2),
        })
        p_iter += passo_eixo

    df_payoff_alt = pd.DataFrame(pontos_payoff)

    df_refs = pd.DataFrame([
        {"preco": round(pm_exercicio, 2), "rotulo": f"Breakeven (R$ {pm_exercicio:.2f})", "cor": "#FC0000", "largura": 2.5},
        {"preco": round(k_sim, 2), "rotulo": f"Strike (R$ {k_sim:.2f})", "cor": "#FFA726", "largura": 2.0},
        {"preco": round(preco_spot, 2), "rotulo": f"Spot (R$ {preco_spot:.2f})", "cor": "#29B6F6", "largura": 2.5},
    ])

    max_lucro = float(df_payoff_alt["resultado"].max()) if not df_payoff_alt.empty else 100.0
    min_prej = float(df_payoff_alt["resultado"].min()) if not df_payoff_alt.empty else -100.0
    amplitude_y = max(abs(max_lucro) * 2.2, abs(min_prej) * 1.15, 100.0)
    y_topo_label = amplitude_y * 0.55
    y_min_chart = -amplitude_y * 0.75

    escala_x_travada = alt.Scale(domain=[faixa_min, faixa_max], zero=False, nice=False)
    escala_y_travada = alt.Scale(domain=[y_min_chart, y_topo_label], zero=False, nice=False)

    curva = alt.Chart(df_payoff_alt).mark_line(color="#26A69A", strokeWidth=3, clip=True).encode(
        x=alt.X("preco:Q", title="Preço no Vencimento (R$)", scale=escala_x_travada),
        y=alt.Y("resultado:Q", title="Resultado Líquido (R$)", scale=escala_y_travada),
        tooltip=[
            alt.Tooltip("preco:Q", title="Preço Venc. (R$)", format=".2f"),
            alt.Tooltip("resultado:Q", title="Resultado (R$)", format=",.2f"),
        ],
    )

    linha_zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color="#6C7386", strokeDash=[3, 3], strokeWidth=1
    ).encode(y=alt.Y("y:Q", scale=escala_y_travada))

    regras_verticais = alt.Chart(df_refs).mark_rule(strokeDash=[5, 4], clip=True).encode(
        x=alt.X("preco:Q", scale=escala_x_travada),
        strokeWidth=alt.StrokeWidth("largura:Q", scale=None, legend=None),
        color=alt.Color("rotulo:N", scale=alt.Scale(
            domain=df_refs["rotulo"].tolist(),
            range=df_refs["cor"].tolist(),
        ), legend=alt.Legend(title="Referências no Vencimento", orient="top")),
        tooltip=[
            alt.Tooltip("rotulo:N", title="Referência"),
            alt.Tooltip("preco:Q", title="Preço (R$)", format=".2f"),
        ],
    )

    grafico_payoff = (curva + linha_zero + regras_verticais).properties(height=300).interactive()
    st.altair_chart(grafico_payoff, width="stretch")

    st.divider()

    # --- SEÇÃO 3: SIMULADOR DE ROLAGEM DE PUT ---
    st.subheader("🔄 Simulador de Rolagem de Put")
    st.caption(
        "Avalie o resultado financeiro líquido, o novo Breakeven e a taxa anualizada ao recomprar a Put atual e abrir uma nova Put no vencimento seguinte."
    )

    with st.container(border=True):
        rl1, rl2, rl3 = st.columns(3)
        with rl1:
            strike_atual_rl = st.number_input(
                "Strike Put Atual (R$):",
                min_value=0.01,
                value=float(k_sim),
                step=0.05,
                format="%.2f",
                key=f"rl_k_atual_{ativo_op}_{k_sim}",
            )
            custo_recompra_rl = st.number_input(
                "Custo de Recompra Atual (R$ / ação):",
                min_value=0.01,
                value=float(round(max(premio_real * 1.6, max(0.05, strike_atual_rl - preco_spot + 0.15)), 2)),
                step=0.01,
                format="%.2f",
                key=f"rl_custo_recompra_{ativo_op}_{k_sim}",
            )

        with rl2:
            idx_venc_prox = 1 if len(lista_vencs) > 1 else 0
            venc_novo_rot = st.selectbox(
                "Novo Vencimento (Destino):",
                rotulos_venc,
                index=idx_venc_prox,
                key=f"rl_venc_novo_{ativo_op}",
            )
            venc_novo_info = next(v for v in lista_vencs if v["rotulo"] == venc_novo_rot)

            strike_novo_rl = st.number_input(
                "Novo Strike Vendido (R$):",
                min_value=0.01,
                value=float(round(max(0.25, strike_atual_rl - 0.25), 2)),
                step=0.05,
                format="%.2f",
                key=f"rl_k_novo_{ativo_op}_{k_sim}",
            )

        with rl3:
            premio_novo_rl = st.number_input(
                "Prêmio Nova Put (R$ / ação):",
                min_value=0.01,
                value=float(round(max(0.05, premio_real * 1.4), 2)),
                step=0.01,
                format="%.2f",
                key=f"rl_premio_novo_{ativo_op}_{k_sim}_{strike_novo_rl}",
            )
            qtd_rl = st.number_input(
                "Quantidade de Contratos:",
                min_value=100,
                max_value=100000,
                value=int(qtd_opcoes),
                step=100,
                key=f"rl_qtd_{ativo_op}",
            )

        fluxo_acao = premio_novo_rl - custo_recompra_rl
        fluxo_total = fluxo_acao * qtd_rl
        novo_breakeven = strike_novo_rl - (premio_real + fluxo_acao)
        diff_strike = strike_novo_rl - strike_atual_rl
        dias_adicionais = max(1, venc_novo_info["dias_uteis"] - venc_info["dias_uteis"])
        taxa_rolagem_periodo = (fluxo_acao / strike_novo_rl) * 100.0
        taxa_rolagem_anual = (
            ((1.0 + fluxo_acao / strike_novo_rl) ** (252.0 / dias_adicionais) - 1.0) * 100.0
            if fluxo_acao > -strike_novo_rl
            else -100.0
        )

        m_rl1, m_rl2, m_rl3, m_rl4 = st.columns(4)
        rotulo_fluxo = "Crédito Líquido na Rolagem" if fluxo_total >= 0 else "Débito Líquido na Rolagem"
        m_rl1.metric(
            rotulo_fluxo,
            f"R$ {fluxo_total:+,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            delta=f"R$ {fluxo_acao:+.2f} / ação",
            border=True,
        )
        m_rl2.metric(
            "Novo Strike vs Atual",
            f"R$ {strike_novo_rl:.2f}",
            delta=f"{diff_strike:+.2f} R$ ({((diff_strike / strike_atual_rl) * 100):+.1f}%)",
            delta_color="inverse",
            border=True,
        )
        m_rl3.metric(
            "Novo Breakeven Acumulado",
            f"R$ {novo_breakeven:.2f}",
            delta=f"{((novo_breakeven - preco_spot) / preco_spot) * 100:+.2f}% abaixo do spot",
            border=True,
        )
        m_rl4.metric(
            f"Retorno sobre Prazo Extra ({dias_adicionais} du)",
            f"{taxa_rolagem_periodo:+.2f}%",
            delta=f"{taxa_rolagem_anual:+.1f}% a.a. sobre novo strike",
            border=True,
        )

    st.divider()

    # --- SEÇÃO 4: CARTEIRA DE PUTS VENDIDAS EM ANDAMENTO ---
    st.subheader("📒 Carteira de Puts Vendidas em Andamento")
    st.caption(
        "Registre suas vendas de Put abertas para acompanhar distância até o exercício, breakeven e garantia comprometida."
    )

    with st.expander("➕ Registrar Nova Venda de Put", expanded=False):
        dp0, dp1, dp2, dp3, dp4, dp5 = st.columns([1.15, 1.0, 1.25, 0.95, 0.95, 0.95])
        with dp0:
            op_codigo = st.text_input(
                "Código Put (B3):",
                value=cod_sim,
                key=f"dp_cd_{ativo_op}_{cod_sim}",
            ).strip().upper()
        with dp1:
            op_ativo = st.selectbox(
                "Ativo:",
                LISTA_CARTEIRA_B3,
                index=LISTA_CARTEIRA_B3.index(ativo_op) if ativo_op in LISTA_CARTEIRA_B3 else 0,
                key=f"dp_at_{ativo_op}",
            )
        with dp2:
            op_venc = st.date_input(
                "Data Vencimento:",
                value=venc_info["data"],
                format="DD/MM/YYYY",
                key=f"dp_vc_{ativo_op}_{venc_info['data']}",
            )
        with dp3:
            op_strike = st.number_input(
                "Strike Real (R$):",
                min_value=0.01,
                value=float(k_sim),
                step=0.05,
                format="%.2f",
                key=f"dp_st_{ativo_op}_{k_sim}",
            )
        with dp4:
            op_premio = st.number_input(
                "Prêmio Rec. (R$):",
                min_value=0.01,
                value=float(premio_real),
                step=0.01,
                format="%.2f",
                key=f"dp_pr_{ativo_op}_{k_sim}_{premio_real}",
            )
        with dp5:
            op_qtd = st.number_input(
                "Quantidade:",
                min_value=100,
                max_value=100000,
                value=int(qtd_opcoes),
                step=100,
                key=f"dp_qt_{ativo_op}_{qtd_opcoes}",
            )

        if st.button("💾 Adicionar Operação à Carteira", width="stretch", key="btn_add_put_carteira"):
            letra_mes = LETRAS_PUT_B3.get(op_venc.month, "X")
            cod_fallback = f"{op_ativo[:4]}{letra_mes}{int(round(op_strike * 10))}"
            st.session_state["puts_vendidas"].append({
                "Codigo": op_codigo if op_codigo else cod_fallback,
                "Ativo": op_ativo,
                "Vencimento": op_venc.strftime("%Y-%m-%d"),
                "Strike": float(op_strike),
                "Premio_Rec": float(op_premio),
                "Qtd": int(op_qtd),
            })
            salvar_estado_supabase()
            st.rerun()







    if st.session_state["puts_vendidas"]:
        hoje_sp = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        linhas_carteira_puts = []
        total_credito_cart = 0.0
        total_garantia_cart = 0.0

        for idx_p, pos in enumerate(st.session_state["puts_vendidas"]):
            tk_p = pos["Ativo"]
            k_p = float(pos["Strike"])
            prem_rec_p = float(pos["Premio_Rec"])
            qtd_p = int(pos["Qtd"])
            dt_venc_p = datetime.strptime(pos["Vencimento"], "%Y-%m-%d").date()
            dias_rest = (dt_venc_p - hoje_sp).days

            spot_p = float(mapa_cotacoes.get(tk_p, (preco_spot if tk_p == ativo_op else k_p, 0.0))[0])
            dist_exerc = ((spot_p - k_p) / k_p) * 100.0
            be_p = k_p - prem_rec_p

            credito_pos = prem_rec_p * qtd_p
            garantia_pos = k_p * qtd_p

            total_credito_cart += credito_pos
            total_garantia_cart += garantia_pos

            status_pos = (
                "⌛ Vencida"
                if dias_rest < 0
                else ("🚨 ITM (Risco Exercício)" if spot_p < k_p else ("⚠️ Atenção (< 3%)" if dist_exerc < 3.0 else "✅ OTM Segura"))
            )

            linhas_carteira_puts.append({
                "#": idx_p + 1,
                "Logo": mapa_logos.get(tk_p, ""),
                "Opção": pos["Codigo"],
                "Ativo": tk_p,
                "Vencimento": dt_venc_p.strftime("%d/%m/%Y"),
                "Dias": dias_rest,
                "Spot (R$)": spot_p,
                "Strike (R$)": k_p,
                "Breakeven (R$)": be_p,
                "Dist. Exercício": dist_exerc,
                "Qtd": qtd_p,
                "Prêmio Rec.": prem_rec_p,
                "Crédito Total (R$)": credito_pos,
                "Garantia (R$)": garantia_pos,
                "Status": status_pos,
            })


        kp1, kp2, kp3 = st.columns(3)
        kp1.metric("Posições Abertas", len(linhas_carteira_puts), border=True)
        kp2.metric(
            "Prêmio Total Recebido",
            f"R$ {total_credito_cart:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            delta=f"{(total_credito_cart / total_garantia_cart * 100):.2f}% sobre garantia" if total_garantia_cart > 0 else None,
            border=True,
        )
        kp3.metric(
            "Garantia Total Comprometida",
            f"R$ {total_garantia_cart:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            border=True,
        )

        df_carteira_puts = pd.DataFrame(linhas_carteira_puts)
        df_carteira_puts["#"] = df_carteira_puts["#"].apply(lambda n: f"\u00A0\u00A0{n}")

        st.dataframe(
            df_carteira_puts,
            width="stretch",
            hide_index=True,
            column_order=[
                "#", "Logo", "Opção", "Ativo", "Vencimento", "Dias",
                "Spot (R$)", "Strike (R$)", "Breakeven (R$)",
                "Dist. Exercício", "Qtd", "Prêmio Rec.",
                "Crédito Total (R$)", "Garantia (R$)", "Status",
            ],
            column_config={
                "#": st.column_config.TextColumn("\u00A0\u00A0#", width=45),
                "Logo": st.column_config.ImageColumn("", width="small"),
                "Spot (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Strike (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Breakeven (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Dist. Exercício": st.column_config.NumberColumn(format="%+.2f%%"),
                "Prêmio Rec.": st.column_config.NumberColumn(format="R$ %.2f"),
                "Crédito Total (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Garantia (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
            },
        )









        if "editando_put_idx" not in st.session_state:
            st.session_state["editando_put_idx"] = None
        if "confirmando_enc_put_idx" not in st.session_state:
            st.session_state["confirmando_enc_put_idx"] = None

        c_exp_p, c_sel_p, c_ed_p, c_rem_p = st.columns([1.3, 1.5, 0.7, 0.7])
        with c_exp_p:
            csv_puts = df_carteira_puts.drop(columns=["Logo"], errors="ignore").to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
            st.download_button(
                label="📥 Exportar Carteira (CSV)",
                data=csv_puts,
                file_name=f"carteira_puts_{hoje_sp.strftime('%Y%m%d')}.csv",
                mime="text/csv",
                width="stretch",
            )
        with c_sel_p:
            opcoes_gerenciar_put = [
                f"{i + 1}. {p['Codigo']} (Strike R$ {p['Strike']:.2f} • {p['Qtd']}x)"
                for i, p in enumerate(st.session_state["puts_vendidas"])
            ]
            sel_put_acao = st.selectbox(
                "Selecionar posição:",
                opcoes_gerenciar_put,
                label_visibility="collapsed",
                key="sel_ger_put",
            )
            idx_put_sel = int(sel_put_acao.split(".")[0]) - 1

        with c_ed_p:
            if st.button("✏️ Editar", width="stretch", key="btn_edit_put"):
                st.session_state["editando_put_idx"] = (
                    None if st.session_state["editando_put_idx"] == idx_put_sel else idx_put_sel
                )
                st.session_state["confirmando_enc_put_idx"] = None
                st.rerun()

        with c_rem_p:
            if st.button("🗑️ Encerrar", width="stretch", key="btn_enc_put"):
                st.session_state["confirmando_enc_put_idx"] = (
                    None if st.session_state["confirmando_enc_put_idx"] == idx_put_sel else idx_put_sel
                )
                st.session_state["editando_put_idx"] = None
                st.rerun()

        # Painel de confirmação antes de encerrar/excluir a posição da carteira
        if (
            st.session_state["confirmando_enc_put_idx"] is not None
            and 0 <= st.session_state["confirmando_enc_put_idx"] < len(st.session_state["puts_vendidas"])
        ):
            idx_conf_p = st.session_state["confirmando_enc_put_idx"]
            pos_conf = st.session_state["puts_vendidas"][idx_conf_p]

            with st.container(border=True):
                st.warning(
                    f"Confirma encerrar/remover a posição **#{idx_conf_p + 1}: `{pos_conf['Codigo']}` ({pos_conf['Ativo']} • Strike R$ {pos_conf['Strike']:.2f} • {pos_conf['Qtd']}x)**?"
                )
                cp_del1, cp_del2, _ = st.columns([1.2, 1.0, 2.8])
                with cp_del1:
                    if st.button("✅ Sim, encerrar", key=f"conf_enc_put_{idx_conf_p}", type="primary", width="stretch"):
                        st.session_state["puts_vendidas"].pop(idx_conf_p)
                        st.session_state["confirmando_enc_put_idx"] = None
                        if st.session_state["editando_put_idx"] == idx_conf_p:
                            st.session_state["editando_put_idx"] = None
                        salvar_estado_supabase()
                        st.toast(f"Posição {pos_conf['Codigo']} encerrada.", icon="🗑️")
                        st.rerun()
                with cp_del2:
                    if st.button("✖️ Cancelar", key=f"canc_enc_put_{idx_conf_p}", width="stretch"):
                        st.session_state["confirmando_enc_put_idx"] = None
                        st.rerun()






        if (
            st.session_state["editando_put_idx"] is not None
            and 0 <= st.session_state["editando_put_idx"] < len(st.session_state["puts_vendidas"])
        ):
            idx_ed_p = st.session_state["editando_put_idx"]
            pos_ed = st.session_state["puts_vendidas"][idx_ed_p]

            with st.container(border=True):
                st.markdown(f"**✏️ Editando Posição #{idx_ed_p + 1}: `{pos_ed['Codigo']}` ({pos_ed['Ativo']})**")
                ep0, ep1, ep2, ep3, ep4, ep5, ep6 = st.columns([1.15, 1.15, 0.95, 0.95, 0.95, 0.85, 0.85])

                with ep0:
                    novo_cod_p = st.text_input(
                        "Código B3:",
                        value=str(pos_ed["Codigo"]),
                        key=f"ed_p_cd_{idx_ed_p}",
                    ).strip().upper()
                with ep1:
                    nova_venc_p = st.date_input(
                        "Vencimento:",
                        value=datetime.strptime(pos_ed["Vencimento"], "%Y-%m-%d").date(),
                        format="DD/MM/YYYY",
                        key=f"ed_p_vc_{idx_ed_p}",
                    )
                with ep2:
                    novo_strike_p = st.number_input(
                        "Strike (R$):",
                        min_value=0.01,
                        value=float(pos_ed["Strike"]),
                        step=0.05,
                        format="%.2f",
                        key=f"ed_p_st_{idx_ed_p}",
                    )
                with ep3:
                    novo_premio_p = st.number_input(
                        "Prêmio Rec. (R$):",
                        min_value=0.01,
                        value=float(pos_ed["Premio_Rec"]),
                        step=0.01,
                        format="%.2f",
                        key=f"ed_p_pr_{idx_ed_p}",
                    )
                with ep4:
                    nova_qtd_p = st.number_input(
                        "Quantidade:",
                        min_value=100,
                        max_value=100000,
                        value=int(pos_ed["Qtd"]),
                        step=100,
                        key=f"ed_p_qt_{idx_ed_p}",
                    )
                with ep5:
                    st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
                    if st.button("💾 Salvar", key=f"save_ed_put_{idx_ed_p}", type="primary", width="stretch"):
                        letra_nova = LETRAS_PUT_B3.get(nova_venc_p.month, "X")
                        cod_sugerido = f"{pos_ed['Ativo'][:4]}{letra_nova}{int(round(novo_strike_p * 10))}"
                        cod_final = novo_cod_p if novo_cod_p else cod_sugerido

                        st.session_state["puts_vendidas"][idx_ed_p] = {
                            "Codigo": cod_final,
                            "Ativo": pos_ed["Ativo"],
                            "Vencimento": nova_venc_p.strftime("%Y-%m-%d"),
                            "Strike": float(novo_strike_p),
                            "Premio_Rec": float(novo_premio_p),
                            "Qtd": int(nova_qtd_p),
                        }
                        st.session_state["editando_put_idx"] = None
                        salvar_estado_supabase()
                        st.rerun()
                with ep6:
                    st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
                    if st.button("✖️ Cancelar", key=f"canc_ed_put_{idx_ed_p}", width="stretch"):
                        st.session_state["editando_put_idx"] = None
                        st.rerun()



    st.divider()

    # --- SEÇÃO 5: RADAR DE CANDIDATAS A VENDA DE PUT NA CARTEIRA ---
    st.subheader("🔍 Radar de Candidatas à Venda de Put (Carteira B3)")
    st.caption("Ativos ordenados pelo menor IFR (14) — papéis descontados onde os prêmios de Put costumam oferecer melhor relação risco/retorno.")

    if "df_scanner" in st.session_state and not st.session_state["df_scanner"].empty:
        df_cand = st.session_state["df_scanner"][["Logo", "Ativo", "Fechamento (R$)", "Variação (%)", "RSI (14)", "Condição", "EMA 9/21 (3D)"]].copy()
        df_cand = df_cand.sort_values("RSI (14)", ascending=True).head(10).reset_index(drop=True)
        st.dataframe(
            df_cand,
            width="stretch",
            hide_index=True,
            column_order=["Logo", "Ativo", "Fechamento (R$)", "Variação (%)", "RSI (14)", "Condição", "EMA 9/21 (3D)"],
            column_config={
                "Logo": st.column_config.ImageColumn("", width="small"),
                "Fechamento (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Variação (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                "RSI (14)": st.column_config.ProgressColumn(format="%.2f", min_value=0, max_value=100),
            },
        )







#########################################################################################################







with aba_carteira:
    st.title("💼 Carteira de Ações (B3)")
    st.caption("Controle suas posições em ações, preço médio, resultado aberto e integração automática com as bordas da Watchlist B3.")

    hoje_cart_sp = datetime.now(ZoneInfo("America/Sao_Paulo")).date()

    # --- 1. FORMULÁRIO PARA REGISTRAR POSIÇÃO EM AÇÕES ---
    with st.expander("➕ Registrar Posição / Compra de Ações", expanded=False):
        ca_c1, ca_c2, ca_c3, ca_c4 = st.columns([1.2, 1.0, 1.0, 1.1])
        with ca_c1:
            idx_ac_padrao = (
                LISTA_CARTEIRA_B3.index(st.session_state["ativo_selecionado"])
                if st.session_state["ativo_selecionado"] in LISTA_CARTEIRA_B3
                else 0
            )
            ac_ativo = st.selectbox("Ativo (B3):", LISTA_CARTEIRA_B3, index=idx_ac_padrao, key="sel_ac_cart")
        with ca_c2:
            ac_qtd = st.number_input("Quantidade:", min_value=1, max_value=1000000, value=100, step=100, key="num_ac_qtd")
        with ca_c3:
            preco_ref_ac = float(mapa_cotacoes.get(ac_ativo, (25.0, 0.0))[0] or 25.0)
            ac_pm = st.number_input(
                "Preço Médio (R$):",
                min_value=0.01,
                value=float(round(preco_ref_ac, 2)),
                step=0.05,
                format="%.2f",
                key=f"num_ac_pm_{ac_ativo}",
            )
        with ca_c4:
            ac_data = st.date_input("Data Compra:", value=hoje_cart_sp, format="DD/MM/YYYY", key="dt_ac_compra")

        if st.button("💾 Salvar Posição na Carteira", type="primary", width="stretch", key="btn_add_acao_cart"):
            st.session_state["acoes_carteira"].append({
                "Ativo": ac_ativo,
                "Qtd": int(ac_qtd),
                "Preco_Medio": float(ac_pm),
                "Data": ac_data.strftime("%Y-%m-%d"),
            })
            salvar_estado_supabase()
            st.toast(f"Posição em {ac_ativo} adicionada!", icon="💼")
            st.rerun()

    st.divider()

    # --- 2. TABELA CONSOLIDADA E MÉTRICAS DA CARTEIRA ---
    if not st.session_state["acoes_carteira"]:
        st.info("Nenhuma posição em ações registrada ainda. Utilize o painel acima para adicionar sua primeira posição.")
    else:
        linhas_acoes_cart = []
        total_investido_ac = 0.0
        total_atual_ac = 0.0

        for idx_ac, pos_ac in enumerate(st.session_state["acoes_carteira"]):
            tk_ac = pos_ac["Ativo"]
            qtd_ac = int(pos_ac["Qtd"])
            pm_ac = float(pos_ac["Preco_Medio"])
            dt_ac_fmt = datetime.strptime(pos_ac.get("Data", hoje_cart_sp.strftime("%Y-%m-%d")), "%Y-%m-%d").strftime("%d/%m/%Y")

            spot_ac = float(mapa_cotacoes.get(tk_ac, (0.0, 0.0))[0])
            if spot_ac <= 0:
                df_tmp_ac, _ = carregar_dados_brapi(tk_ac, "3mo", "1d", token_brapi)
                spot_ac = float(df_tmp_ac.iloc[-1]["close"]) if not df_tmp_ac.empty else pm_ac

            custo_tot = pm_ac * qtd_ac
            valor_atual = spot_ac * qtd_ac
            lucro_rs = valor_atual - custo_tot
            lucro_pct = ((spot_ac - pm_ac) / pm_ac) * 100.0 if pm_ac > 0 else 0.0
            tem_put_ac = tk_ac in ativos_com_put

            total_investido_ac += custo_tot
            total_atual_ac += valor_atual

            linhas_acoes_cart.append({
                "#": f"\u00A0\u00A0{idx_ac + 1}",
                "Logo": mapa_logos.get(tk_ac, ""),
                "Ativo": tk_ac,
                "Data Compra": dt_ac_fmt,
                "Qtd": qtd_ac,
                "Preço Médio (R$)": pm_ac,
                "Cotação Atual (R$)": spot_ac,
                "Total Investido (R$)": custo_tot,
                "Valor Atual (R$)": valor_atual,
                "Resultado (R$)": lucro_rs,
                "Rentab. (%)": lucro_pct,
                "Opções": "🎯 Put Aberta" if tem_put_ac else "—",
            })

        res_total_ac = total_atual_ac - total_investido_ac
        rent_total_ac = (res_total_ac / total_investido_ac) * 100.0 if total_investido_ac > 0 else 0.0

        ka1, ka2, ka3, ka4 = st.columns(4)
        ka1.metric("Posições em Ações", len(linhas_acoes_cart), border=True)
        ka2.metric(
            "Capital Investido",
            f"R$ {total_investido_ac:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            border=True,
        )
        ka3.metric(
            "Patrimônio Atual",
            f"R$ {total_atual_ac:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            border=True,
        )
        ka4.metric(
            "Resultado Aberto",
            f"R$ {res_total_ac:+,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            delta=f"{rent_total_ac:+.2f}%",
            border=True,
        )

        df_acoes_cart = pd.DataFrame(linhas_acoes_cart)
        st.dataframe(
            df_acoes_cart,
            width="stretch",
            hide_index=True,
            column_order=[
                "#", "Logo", "Ativo", "Data Compra", "Qtd",
                "Preço Médio (R$)", "Cotação Atual (R$)",
                "Total Investido (R$)", "Valor Atual (R$)",
                "Resultado (R$)", "Rentab. (%)", "Opções",
            ],
            column_config={
                "#": st.column_config.TextColumn("\u00A0\u00A0#", width=45),
                "Logo": st.column_config.ImageColumn("", width="small"),
                "Preço Médio (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Cotação Atual (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Total Investido (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Valor Atual (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "Resultado (R$)": st.column_config.NumberColumn(format="R$ %+.2f"),
                "Rentab. (%)": st.column_config.NumberColumn(format="%+.2f%%"),
            },
        )
        # --- 3. GERENCIAMENTO (EXPORTAR, EDITAR E ENCERRAR POSIÇÃO) ---
        if "editando_acao_idx" not in st.session_state:
            st.session_state["editando_acao_idx"] = None
        if "confirmando_enc_acao_idx" not in st.session_state:
            st.session_state["confirmando_enc_acao_idx"] = None

        c_exp_ac, c_sel_ac, c_ed_ac, c_rem_ac = st.columns([1.3, 1.5, 0.7, 0.7])
        with c_exp_ac:
            csv_acoes = df_acoes_cart.drop(columns=["Logo"], errors="ignore").to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
            st.download_button(
                label="📥 Exportar Carteira (CSV)",
                data=csv_acoes,
                file_name=f"carteira_acoes_{hoje_cart_sp.strftime('%Y%m%d')}.csv",
                mime="text/csv",
                width="stretch",
            )
        with c_sel_ac:
            opcoes_ger_ac = [
                f"{i + 1}. {a['Ativo']} ({a['Qtd']}x @ PM R$ {a['Preco_Medio']:.2f})"
                for i, a in enumerate(st.session_state["acoes_carteira"])
            ]
            sel_ac_ger = st.selectbox("Selecionar posição:", opcoes_ger_ac, label_visibility="collapsed", key="sel_ger_ac")
            idx_ac_sel = int(sel_ac_ger.split(".")[0]) - 1

        with c_ed_ac:
            if st.button("✏️ Editar", width="stretch", key="btn_edit_ac"):
                st.session_state["editando_acao_idx"] = (
                    None if st.session_state["editando_acao_idx"] == idx_ac_sel else idx_ac_sel
                )
                st.session_state["confirmando_enc_acao_idx"] = None
                st.rerun()

        with c_rem_ac:
            if st.button("🗑️ Encerrar", width="stretch", key="btn_enc_ac"):
                st.session_state["confirmando_enc_acao_idx"] = (
                    None if st.session_state["confirmando_enc_acao_idx"] == idx_ac_sel else idx_ac_sel
                )
                st.session_state["editando_acao_idx"] = None
                st.rerun()

        # Confirmação antes de encerrar posição
        if (
            st.session_state["confirmando_enc_acao_idx"] is not None
            and 0 <= st.session_state["confirmando_enc_acao_idx"] < len(st.session_state["acoes_carteira"])
        ):
            idx_conf_ac = st.session_state["confirmando_enc_acao_idx"]
            pos_conf_ac = st.session_state["acoes_carteira"][idx_conf_ac]
            with st.container(border=True):
                st.warning(
                    f"Confirma encerrar/remover a posição **#{idx_conf_ac + 1}: `{pos_conf_ac['Ativo']}` ({pos_conf_ac['Qtd']}x @ R$ {pos_conf_ac['Preco_Medio']:.2f})**?"
                )
                ca_c1, ca_c2, _ = st.columns([1.2, 1.0, 2.8])
                with ca_c1:
                    if st.button("✅ Sim, encerrar", key=f"conf_enc_ac_{idx_conf_ac}", type="primary", width="stretch"):
                        st.session_state["acoes_carteira"].pop(idx_conf_ac)
                        st.session_state["confirmando_enc_acao_idx"] = None
                        if st.session_state["editando_acao_idx"] == idx_conf_ac:
                            st.session_state["editando_acao_idx"] = None
                        salvar_estado_supabase()
                        st.toast(f"Posição em {pos_conf_ac['Ativo']} encerrada.", icon="🗑️")
                        st.rerun()
                with ca_c2:
                    if st.button("✖️ Cancelar", key=f"canc_enc_ac_{idx_conf_ac}", width="stretch"):
                        st.session_state["confirmando_enc_acao_idx"] = None
                        st.rerun()

        # Edição inline da posição em ações
        if (
            st.session_state["editando_acao_idx"] is not None
            and 0 <= st.session_state["editando_acao_idx"] < len(st.session_state["acoes_carteira"])
        ):
            idx_ed_ac = st.session_state["editando_acao_idx"]
            pos_ed_ac = st.session_state["acoes_carteira"][idx_ed_ac]
            with st.container(border=True):
                st.markdown(f"**✏️ Editando Posição #{idx_ed_ac + 1}: `{pos_ed_ac['Ativo']}`**")
                ea1, ea2, ea3, ea4, ea5 = st.columns([1.0, 1.0, 1.1, 0.85, 0.85])
                with ea1:
                    nova_qtd_ac = st.number_input("Quantidade:", min_value=1, max_value=1000000, value=int(pos_ed_ac["Qtd"]), step=100, key=f"ed_ac_qt_{idx_ed_ac}")
                with ea2:
                    novo_pm_ac = st.number_input("Preço Médio (R$):", min_value=0.01, value=float(pos_ed_ac["Preco_Medio"]), step=0.05, format="%.2f", key=f"ed_ac_pm_{idx_ed_ac}")
                with ea3:
                    nova_dt_ac = st.date_input("Data Compra:", value=datetime.strptime(pos_ed_ac.get("Data", hoje_cart_sp.strftime("%Y-%m-%d")), "%Y-%m-%d").date(), format="DD/MM/YYYY", key=f"ed_ac_dt_{idx_ed_ac}")
                with ea4:
                    st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
                    if st.button("💾 Salvar", key=f"sv_ed_ac_{idx_ed_ac}", type="primary", width="stretch"):
                        st.session_state["acoes_carteira"][idx_ed_ac] = {
                            "Ativo": pos_ed_ac["Ativo"],
                            "Qtd": int(nova_qtd_ac),
                            "Preco_Medio": float(novo_pm_ac),
                            "Data": nova_dt_ac.strftime("%Y-%m-%d"),
                        }
                        st.session_state["editando_acao_idx"] = None
                        salvar_estado_supabase()
                        st.rerun()
                with ea5:
                    st.markdown("<div style='padding-top: 28px;'></div>", unsafe_allow_html=True)
                    if st.button("✖️ Cancelar", key=f"cn_ed_ac_{idx_ed_ac}", width="stretch"):
                        st.session_state["editando_acao_idx"] = None
                        st.rerun()









#########################################################################################################


with aba_fundamentos:
    ativo_fund = st.session_state["ativo_selecionado"]

    logo_fund = mapa_logos.get(ativo_fund, "")
    img_fund_html = (
        f'<img src="{logo_fund}" width="40" height="40" '
        f'style="border-radius: 5px; object-fit: cover; background: #1E222D; border: 1px solid #2A2E39;">'
        if logo_fund
        else ""
    )

    st.markdown(
        f"""
        <div style="margin: 4px 0 6px 0; display: flex; align-items: center; gap: 14px;">
            {img_fund_html}
            <span style="font-size: 2.15rem; font-weight: 700; color: #FAFAFA; line-height: 1.2;">
                🏛️ Análise Fundamentalista — {ativo_fund}
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.caption("Múltiplos de valuation, rentabilidade, endividamento, CAGR e perfil corporativo (sincronizado com a Watchlist B3).")

    # Função auxiliar compartilhada entre a visão individual e a tabela comparativa
    def _obter_cagr_dre(dados_dict: dict, campo: str):
        dre_bloco = dados_dict.get("incomeStatementHistory") or {}
        registros = (
            dre_bloco.get("incomeStatementHistory")
            if isinstance(dre_bloco, dict)
            else (dre_bloco if isinstance(dre_bloco, list) else [])
        )

        serie_valida = []
        for reg in registros:
            if not isinstance(reg, dict):
                continue
            val_bruto = reg.get(campo)
            if isinstance(val_bruto, dict):
                val_bruto = val_bruto.get("raw")
            dt_raw = reg.get("endDate")
            if isinstance(dt_raw, dict):
                dt_raw = dt_raw.get("fmt") or dt_raw.get("raw")

            try:
                v_num = float(val_bruto)
            except (TypeError, ValueError):
                continue

            ano_ref = None
            if isinstance(dt_raw, (int, float)):
                ano_ref = datetime.fromtimestamp(dt_raw).year
            elif isinstance(dt_raw, str) and len(dt_raw) >= 4:
                try:
                    ano_ref = int(dt_raw[:4])
                except ValueError:
                    pass

            if ano_ref is not None and not math.isnan(v_num):
                serie_valida.append((ano_ref, v_num))

        serie_valida.sort(key=lambda x: x[0])
        dedup = {ano_r: val_r for ano_r, val_r in serie_valida}
        pontos = sorted(dedup.items())

        if len(pontos) < 2:
            return None, 0, None, None

        ano_ini, val_ini = pontos[0]
        ano_fim, val_fim = pontos[-1]
        n_anos = ano_fim - ano_ini

        if n_anos <= 0 or val_ini <= 0 or val_fim <= 0:
            return None, n_anos, ano_ini, ano_fim

        cagr_pct = (((val_fim / val_ini) ** (1.0 / n_anos)) - 1.0) * 100.0
        return cagr_pct, n_anos, ano_ini, ano_fim

    if ativo_fund in {"BOVA11", "SMAL11", "IVVB11", "GOLD11"}:
        st.info(
            f"**{ativo_fund}** é um **ETF (fundo de índice)** e não possui balanço patrimonial ou múltiplos corporativos. "
            "Selecione uma ação na **Watchlist B3** (ex.: `PETR4`, `VALE3`, `ITUB4`, `BBAS3`, `WEGE3`) para visualizar seus fundamentos."
        )
    else:
        dados_f, erro_f = carregar_fundamentos_brapi(ativo_fund, token_brapi)

        perfil = dados_f.get("summaryProfile") or {}
        stats = dados_f.get("defaultKeyStatistics") or {}
        fin = dados_f.get("financialData") or {}

        if erro_f or (not stats and not fin and not perfil):
            st.warning(
                f"Dados fundamentalistas detalhados indisponíveis para **{ativo_fund}** no momento ({erro_f or 'módulos vazios na API'})."
            )
        else:
            def _num(d: dict, chave: str):
                val = d.get(chave)
                if isinstance(val, dict):
                    val = val.get("raw")
                try:
                    f_v = float(val) if val is not None else None
                    return None if (f_v is None or math.isnan(f_v)) else f_v
                except (TypeError, ValueError):
                    return None

            def _fmt_num(val, sufixo: str = "", prefixo: str = "", casas: int = 2) -> str:
                if val is None or math.isnan(val):
                    return "—"
                return f"{prefixo}{val:,.{casas}f}{sufixo}".replace(",", "X").replace(".", ",").replace("X", ".")

            def _fmt_pct(val) -> str:
                if val is None or math.isnan(val):
                    return "—"
                v_pct = val * 100.0 if abs(val) <= 3.0 else val
                return f"{v_pct:+.2f}%".replace(".", ",")

            def _fmt_bi(val) -> str:
                if val is None or math.isnan(val) or val == 0:
                    return "—"
                if abs(val) >= 1e9:
                    return f"R$ {val / 1e9:,.2f} bi".replace(",", "X").replace(".", ",").replace("X", ".")
                return f"R$ {val / 1e6:,.1f} mi".replace(",", "X").replace(".", ",").replace("X", ".")

            nome_empresa = dados_f.get("longName") or dados_f.get("shortName") or ativo_fund
            setor_emp = perfil.get("sector") or "Setor não informado"
            industria_emp = perfil.get("industry") or ""
            site_emp = perfil.get("website") or ""
            fonte_dados = dados_f.get("_fonte") or "Brapi API"

            preco_atual_f = _num(dados_f, "regularMarketPrice") or mapa_cotacoes.get(ativo_fund, (0.0, 0.0))[0]
            lpa = _num(stats, "trailingEps") or _num(dados_f, "earningsPerShare")
            vpa = _num(stats, "bookValue")
            pl = _num(dados_f, "priceEarnings") or _num(stats, "trailingPE") or (
                _num(fin, "currentPrice") / lpa if (_num(fin, "currentPrice") and lpa and lpa > 0) else None
            )
            pvp = _num(stats, "priceToBook") or (preco_atual_f / vpa if (preco_atual_f and vpa and vpa > 0) else None)
            ev_ebitda = _num(stats, "enterpriseToEbitda")
            mkt_cap = _num(dados_f, "marketCap") or _num(stats, "enterpriseValue")

            roe = _num(fin, "returnOnEquity")
            margem_liq = _num(fin, "profitMargins") or _num(stats, "profitMargins")

            divida_total = _num(fin, "totalDebt")
            caixa_total = _num(fin, "totalCash")
            ebitda_val = _num(fin, "ebitda")
            liq_corrente = _num(fin, "currentRatio")
            dl_ebitda = (
                ((divida_total - (caixa_total or 0.0)) / ebitda_val)
                if (divida_total is not None and ebitda_val and ebitda_val > 0)
                else None
            )

            dy_12m = _num(stats, "dividendYield")
            if dy_12m is None:
                divs_hist = (dados_f.get("dividendsData") or {}).get("cashDividends") or []
                if divs_hist and preco_atual_f > 0:
                    limite_12m = datetime.now(ZoneInfo("America/Sao_Paulo")).date() - timedelta(days=365)
                    soma_divs = 0.0
                    for dv in divs_hist:
                        dt_pag = str(dv.get("paymentDate") or dv.get("approvedOn") or "")[:10]
                        try:
                            if datetime.strptime(dt_pag, "%Y-%m-%d").date() >= limite_12m:
                                soma_divs += float(dv.get("rate") or 0.0)
                        except ValueError:
                            pass
                    if soma_divs > 0:
                        dy_12m = soma_divs / preco_atual_f

            graham_val = math.sqrt(22.5 * lpa * vpa) if (lpa and vpa and lpa > 0 and vpa > 0) else None
            upside_graham = (
                ((graham_val - preco_atual_f) / preco_atual_f) * 100.0
                if (graham_val and preco_atual_f > 0)
                else None
            )

            st.subheader("📊 Valuation & Preço Justo")
            v1, v2, v3, v4 = st.columns(4)
            v1.metric("P/L (Preço / Lucro)", _fmt_num(pl, sufixo="x"), border=True)
            v2.metric("P/VP (Preço / VPA)", _fmt_num(pvp, sufixo="x"), border=True)
            v3.metric("EV / EBITDA", _fmt_num(ev_ebitda, sufixo="x"), border=True)
            v4.metric("Valor de Mercado", _fmt_bi(mkt_cap), border=True)

            st.subheader("💰 Rentabilidade & Proventos")
            r_f1, r_f2, r_f3, r_f4 = st.columns(4)
            r_f1.metric("ROE (Retorno s/ PL)", _fmt_pct(roe), border=True)
            r_f2.metric("Margem Líquida", _fmt_pct(margem_liq), border=True)
            r_f3.metric("Dividend Yield (12M)", _fmt_pct(dy_12m), border=True)
            r_f4.metric(
                "Preço Justo (Graham)",
                _fmt_num(graham_val, prefixo="R$ "),
                delta=f"Potencial: {upside_graham:+.1f}%" if upside_graham is not None else None,
                border=True,
            )

            st.subheader("🏦 Saúde Financeira & Endividamento")
            s_f1, s_f2, s_f3, s_f4 = st.columns(4)
            s_f1.metric("Dívida Líquida / EBITDA", _fmt_num(dl_ebitda, sufixo="x"), border=True)
            s_f2.metric("Liquidez Corrente", _fmt_num(liq_corrente, sufixo="x"), border=True)
            s_f3.metric("Caixa Total", _fmt_bi(caixa_total), border=True)
            s_f4.metric("Dívida Bruta Total", _fmt_bi(divida_total), border=True)

            # --- CRESCIMENTO HISTÓRICO COMPOSTO (CAGR) ---
            cagr_rec, anos_rec, a_ini_r, a_fim_r = _obter_cagr_dre(dados_f, "totalRevenue")
            cagr_luc, anos_luc, a_ini_l, a_fim_l = _obter_cagr_dre(dados_f, "netIncome")

            st.subheader("📈 Crescimento Histórico Composto (CAGR)")
            c_g1, c_g2 = st.columns(2)
            with c_g1:
                rotulo_rec = f"CAGR Receita ({anos_rec}A)" if anos_rec > 0 else "CAGR Receita"
                delta_rec = f"Período: {a_ini_r} → {a_fim_r}" if (a_ini_r and a_fim_r) else None
                c_g1.metric(
                    rotulo_rec,
                    f"{cagr_rec:+.2f}% a.a.".replace(".", ",") if cagr_rec is not None else "—",
                    delta=delta_rec,
                    delta_color="off",
                    border=True,
                )
            with c_g2:
                rotulo_luc = f"CAGR Lucro Líquido ({anos_luc}A)" if anos_luc > 0 else "CAGR Lucro Líquido"
                delta_luc = f"Período: {a_ini_l} → {a_fim_l}" if (a_ini_l and a_fim_l) else None
                c_g2.metric(
                    rotulo_luc,
                    f"{cagr_luc:+.2f}% a.a.".replace(".", ",") if cagr_luc is not None else "—",
                    delta=delta_luc,
                    delta_color="off",
                    border=True,
                )




            # --- GRÁFICO HISTÓRICO DA DRE (RECEITA, LUCRO LÍQUIDO E MARGEM %) ---
            dre_bloco_graf = dados_f.get("incomeStatementHistory") or {}
            registros_dre = (
                dre_bloco_graf.get("incomeStatementHistory")
                if isinstance(dre_bloco_graf, dict)
                else (dre_bloco_graf if isinstance(dre_bloco_graf, list) else [])
            )

            linhas_barras_dre = []
            linhas_margem_dre = []
            anos_vistos = set()

            for reg in registros_dre:
                if not isinstance(reg, dict):
                    continue
                dt_raw = reg.get("endDate")
                if isinstance(dt_raw, dict):
                    dt_raw = dt_raw.get("fmt") or dt_raw.get("raw")

                ano_str = None
                if isinstance(dt_raw, (int, float)):
                    ano_str = str(datetime.fromtimestamp(dt_raw).year)
                elif isinstance(dt_raw, str) and len(dt_raw) >= 4 and dt_raw[:4].isdigit():
                    ano_str = dt_raw[:4]

                if not ano_str or ano_str in anos_vistos:
                    continue

                rec_val = _num(reg, "totalRevenue")
                luc_val = _num(reg, "netIncome")

                if rec_val is not None or luc_val is not None:
                    anos_vistos.add(ano_str)
                    if rec_val is not None:
                        linhas_barras_dre.append({
                            "Ano": ano_str,
                            "Indicador": "Receita Líquida",
                            "Valor (R$ Bi)": round(rec_val / 1e9, 2),
                        })
                    if luc_val is not None:
                        linhas_barras_dre.append({
                            "Ano": ano_str,
                            "Indicador": "Lucro Líquido",
                            "Valor (R$ Bi)": round(luc_val / 1e9, 2),
                        })
                    if rec_val and rec_val > 0 and luc_val is not None:
                        linhas_margem_dre.append({
                            "Ano": ano_str,
                            "Margem Líquida (%)": round((luc_val / rec_val) * 100.0, 2),
                        })

            if linhas_barras_dre:
                df_dre_plot = pd.DataFrame(linhas_barras_dre).sort_values("Ano")

                barras_dre = (
                    alt.Chart(df_dre_plot)
                    .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                    .encode(
                        x=alt.X("Ano:N", title="Exercício Anual", axis=alt.Axis(labelAngle=0)),
                        xOffset=alt.XOffset("Indicador:N"),
                        y=alt.Y("Valor (R$ Bi):Q", title="R$ Bilhões"),
                        color=alt.Color(
                            "Indicador:N",
                            scale=alt.Scale(
                                domain=["Receita Líquida", "Lucro Líquido"],
                                range=["#29B6F6", "#26A69A"],
                            ),
                            legend=alt.Legend(title="", orient="top"),
                        ),
                        tooltip=[
                            alt.Tooltip("Ano:N", title="Ano"),
                            alt.Tooltip("Indicador:N", title="Conta DRE"),
                            alt.Tooltip("Valor (R$ Bi):Q", title="Valor (R$ Bi)", format=",.2f"),
                        ],
                    )
                )

                if linhas_margem_dre:
                    df_margem_plot = pd.DataFrame(linhas_margem_dre).sort_values("Ano")

                    linha_margem = (
                        alt.Chart(df_margem_plot)
                        .mark_line(color="#FFA726", strokeWidth=2.5, point=alt.OverlayMarkDef(color="#FFA726", size=70))
                        .encode(
                            x=alt.X("Ano:N"),
                            y=alt.Y(
                                "Margem Líquida (%):Q",
                                title="Margem Líquida (%)",
                                axis=alt.Axis(orient="right", titleColor="#FFA726", labelColor="#FFA726"),
                            ),
                            tooltip=[
                                alt.Tooltip("Ano:N", title="Ano"),
                                alt.Tooltip("Margem Líquida (%):Q", title="Margem Líquida (%)", format="+.2f"),
                            ],
                        )
                    )

                    rotulos_margem = (
                        alt.Chart(df_margem_plot)
                        .mark_text(dy=-12, color="#FFA726", fontWeight="bold", fontSize=11)
                        .encode(
                            x=alt.X("Ano:N"),
                            y=alt.Y("Margem Líquida (%):Q"),
                            text=alt.Text("Margem Líquida (%):Q", format=".1f"),
                        )
                    )

                    grafico_dre = (
                        alt.layer(barras_dre, linha_margem + rotulos_margem)
                        .resolve_scale(y="independent")
                        .properties(height=300)
                    )
                else:
                    grafico_dre = barras_dre.properties(height=300)

                st.altair_chart(grafico_dre, width="stretch")


                

            # --- TABELA DE HISTÓRICO DE DIVIDENDOS E JCP ---
            st.subheader("💸 Histórico de Proventos Pagos (Dividendos & JCP)")
            cash_divs = (dados_f.get("dividendsData") or {}).get("cashDividends") or []

            if not cash_divs:
                st.info(f"Nenhum registro recente de dividendos ou JCP encontrado para **{ativo_fund}**.")
            else:
                linhas_divs = []
                for dv in cash_divs:
                    valor_cota = _num(dv, "rate")
                    if valor_cota is None or valor_cota <= 0:
                        continue

                    dt_pag_raw = str(dv.get("paymentDate") or "")[:10]
                    dt_com_raw = str(dv.get("lastDatePrior") or dv.get("approvedOn") or "")[:10]
                    tipo_prov = str(dv.get("label") or "Provento").strip().upper()

                    def _fmt_data_br(dt_iso: str) -> str:
                        try:
                            return datetime.strptime(dt_iso, "%Y-%m-%d").strftime("%d/%m/%Y")
                        except ValueError:
                            return "—"

                    yield_na_data = (valor_cota / preco_atual_f) * 100.0 if preco_atual_f > 0 else None

                    linhas_divs.append({
                        "_ordem": dt_pag_raw or dt_com_raw,
                        "Data Pagamento": _fmt_data_br(dt_pag_raw),
                        "Data COM": _fmt_data_br(dt_com_raw),
                        "Tipo": tipo_prov,
                        "Valor por Ação (R$)": valor_cota,
                        "Yield s/ Cotação Atual": yield_na_data,
                    })

                if linhas_divs:
                    df_divs = (
                        pd.DataFrame(linhas_divs)
                        .sort_values("_ordem", ascending=False)
                        .drop(columns=["_ordem"])
                        .head(15)
                        .reset_index(drop=True)
                    )

                    st.dataframe(
                        df_divs,
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "Valor por Ação (R$)": st.column_config.NumberColumn(format="R$ %.4f"),
                            "Yield s/ Cotação Atual": st.column_config.NumberColumn(format="%.2f%%"),
                        },
                    )


                    # --- GRÁFICO DE PROVENTOS ACUMULADOS POR ANO ---
                    soma_por_ano = {}
                    for item_d in linhas_divs:
                        dt_ref = item_d.get("_ordem", "")
                        if len(dt_ref) >= 4 and dt_ref[:4].isdigit():
                            ano_d = dt_ref[:4]
                            soma_por_ano[ano_d] = soma_por_ano.get(ano_d, 0.0) + item_d["Valor por Ação (R$)"]

                    if soma_por_ano:
                        df_divs_ano = pd.DataFrame([
                            {"Ano": ano_k, "Total Pago (R$/ação)": round(val_k, 4)}
                            for ano_k, val_k in sorted(soma_por_ano.items())
                        ])

                        barras_divs = (
                            alt.Chart(df_divs_ano)
                            .mark_bar(color="#26A69A", cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                            .encode(
                                x=alt.X("Ano:N", title="Ano", axis=alt.Axis(labelAngle=0)),
                                y=alt.Y("Total Pago (R$/ação):Q", title="Total Pago (R$ / ação)"),
                                tooltip=[
                                    alt.Tooltip("Ano:N", title="Ano"),
                                    alt.Tooltip("Total Pago (R$/ação):Q", title="Total (R$/ação)", format=",.4f"),
                                ],
                            )
                        )

                        rotulos_divs = (
                            alt.Chart(df_divs_ano)
                            .mark_text(dy=-8, color="#E2E8F0", fontWeight="bold", fontSize=11)
                            .encode(
                                x=alt.X("Ano:N"),
                                y=alt.Y("Total Pago (R$/ação):Q"),
                                text=alt.Text("Total Pago (R$/ação):Q", format=".2f"),
                            )
                        )

                        grafico_divs_ano = (barras_divs + rotulos_divs).properties(
                            height=240,
                            title="Proventos Acumulados por Ano (R$ / ação)",
                        )
                        st.altair_chart(grafico_divs_ano, width="stretch")


                else:
                    st.info(f"Sem valores válidos de proventos para exibir para **{ativo_fund}**.")



    st.divider()

    # Comparativo Rápido entre Empresas da Watchlist
    st.subheader("📋 Comparativo Fundamentalista da Watchlist B3")
    st.caption("Carregue os múltiplos lado a lado para comparar empresas da sua Watchlist (exclui ETFs).")

    if st.button("🔎 Carregar Comparativo Fundamentalista", key="btn_comp_fund"):
        def _to_float(val):
            if isinstance(val, dict):
                val = val.get("raw")
            try:
                f_val = float(val) if val is not None else None
                return None if (f_val is None or math.isnan(f_val)) else f_val
            except (TypeError, ValueError):
                return None

        etfs_ignorar = {"BOVA11", "SMAL11", "IVVB11", "GOLD11"}
        acoes_wl = [t for t in LISTA_CARTEIRA_B3 if t not in etfs_ignorar]
        linhas_comp_f = []
        barra_f = st.progress(0, text="Consultando fundamentos da carteira...")

        for i_f, tk_f in enumerate(acoes_wl):
            barra_f.progress((i_f + 1) / max(1, len(acoes_wl)), text=f"Lendo fundamentos de {tk_f}...")
            df_item, err_item = carregar_fundamentos_brapi(tk_f, token_brapi)
            st_i = df_item.get("defaultKeyStatistics") or {}
            fn_i = df_item.get("financialData") or {}
            pf_i = df_item.get("summaryProfile") or {}

            if not err_item and (st_i or fn_i):
                p_i = _to_float(df_item.get("regularMarketPrice")) or mapa_cotacoes.get(tk_f, (0.0, 0.0))[0]
                vpa_i = _to_float(st_i.get("bookValue"))
                pl_i = _to_float(df_item.get("priceEarnings")) or _to_float(st_i.get("trailingPE"))
                pvp_i = _to_float(st_i.get("priceToBook")) or (p_i / vpa_i if (p_i > 0 and vpa_i and vpa_i > 0) else None)
                roe_i = _to_float(fn_i.get("returnOnEquity"))
                mg_i = _to_float(fn_i.get("profitMargins")) or _to_float(st_i.get("profitMargins"))
                cagr_rec_i, _, _, _ = _obter_cagr_dre(df_item, "totalRevenue")
                cagr_luc_i, _, _, _ = _obter_cagr_dre(df_item, "netIncome")

                linhas_comp_f.append({
                    "Logo": mapa_logos.get(tk_f, ""),
                    "Ativo": tk_f,
                    "Setor": pf_i.get("sector") or "—",
                    "Cotação (R$)": p_i,
                    "P/L": pl_i,
                    "P/VP": pvp_i,
                    "ROE (%)": (roe_i * 100.0 if abs(roe_i) <= 3.0 else roe_i) if roe_i is not None else None,
                    "Margem Líq. (%)": (mg_i * 100.0 if abs(mg_i) <= 3.0 else mg_i) if mg_i is not None else None,
                    "CAGR Rec. (%)": cagr_rec_i,
                    "CAGR Luc. (%)": cagr_luc_i,
                    "Fonte": df_item.get("_fonte") or "Brapi API",
                })
            time.sleep(0.1)

        barra_f.empty()
        st.session_state["df_comp_fundamentos"] = pd.DataFrame(linhas_comp_f)

    if "df_comp_fundamentos" in st.session_state and not st.session_state["df_comp_fundamentos"].empty:
        df_cf = st.session_state["df_comp_fundamentos"]
        st.dataframe(
            df_cf,
            width="stretch",
            hide_index=True,
            column_order=[
                "Logo", "Ativo", "Setor", "Cotação (R$)", "P/L", "P/VP",
                "ROE (%)", "Margem Líq. (%)", "CAGR Rec. (%)", "CAGR Luc. (%)", "Fonte",
            ],
            column_config={
                "Logo": st.column_config.ImageColumn("", width="small"),
                "Cotação (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
                "P/L": st.column_config.NumberColumn(format="%.2fx"),
                "P/VP": st.column_config.NumberColumn(format="%.2fx"),
                "ROE (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "Margem Líq. (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "CAGR Rec. (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                "CAGR Luc. (%)": st.column_config.NumberColumn(format="%+.2f%%"),
            },
        )

        csv_fund = df_cf.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
        st.download_button(
            label="📥 Baixar Comparativo Fundamentalista (CSV)",
            data=csv_fund,
            file_name=f"fundamentos_b3_{datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y%m%d')}.csv",
            mime="text/csv",
        )


#########################################################################################################



with aba_ideias:
    st.title("💡 Banco de Ideias")
    st.caption("Registre sugestões de melhorias, acompanhe o autor, a prioridade e o status de implementação (sincronizado com a nuvem).")

    OPCOES_STATUS_IDEIA = [
        "💡 Nova Ideia",
        "🔍 Em Análise",
        "🚧 Em Desenvolvimento",
        "✅ Implementada",
        "⏸️ Arquivada",
    ]

    OPCOES_PRIORIDADE_IDEIA = [
        "🔴 Prioridade 1",
        "🟡 Prioridade 2",
        "🟢 Prioridade 3",
    ]

    # --- 1. FORMULÁRIO PARA CADASTRAR NOVA IDEIA ---
    with st.expander("➕ Cadastrar Nova Ideia / Melhoria", expanded=False):
        ci1, ci2, ci3, ci4 = st.columns([2.0, 0.9, 1.0, 1.1])
        with ci1:
            titulo_ideia = st.text_input(
                "Título da Ideia:",
                placeholder="Ex: Adicionar indicador MACD no gráfico principal",
                key="inp_titulo_ideia",
            ).strip()
        with ci2:
            autor_ideia = st.selectbox(
                "Autor:",
                ["Daniel", "Matheus", "Maurício", "Outro"],
                key="sel_autor_ideia",
            )
        with ci3:
            prioridade_ideia = st.selectbox(
                "Prioridade:",
                OPCOES_PRIORIDADE_IDEIA,
                index=1,
                key="sel_prioridade_ideia",
            )
        with ci4:
            status_ideia = st.selectbox(
                "Status de Implementação:",
                OPCOES_STATUS_IDEIA,
                index=0,
                key="sel_status_ideia",
            )

        desc_ideia = st.text_area(
            "Descrição / Detalhes (opcional):",
            placeholder="Descreva como a funcionalidade deve operar ou qual problema ela resolve...",
            height=80,
            key="txt_desc_ideia",
        ).strip()

        if st.button("💾 Salvar Ideia", type="primary", width="stretch", key="btn_salvar_ideia"):
            if not titulo_ideia:
                st.warning("Informe pelo menos o **Título da Ideia** antes de salvar.")
            else:
                agora_id = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y %H:%M")
                st.session_state["ideias_app"].insert(0, {
                    "id": f"id_{int(time.time() * 1000)}",
                    "titulo": titulo_ideia,
                    "descricao": desc_ideia,
                    "autor": autor_ideia,
                    "prioridade": prioridade_ideia,
                    "status": status_ideia,
                    "data": agora_id,
                })
                salvar_estado_supabase()
                st.toast("Ideia registrada com sucesso!", icon="💡")
                st.rerun()

    st.divider()

    # --- 2. RESUMO E FILTROS ---
    lista_ideias = st.session_state.get("ideias_app", [])

    if not lista_ideias:
        st.info("Nenhuma ideia cadastrada ainda. Utilize o formulário acima para registrar a primeira sugestão!")
    else:
        qtd_total_id = len(lista_ideias)
        qtd_dev_id = sum(1 for x in lista_ideias if x.get("status") in ("💡 Nova Ideia", "🔍 Em Análise", "🚧 Em Desenvolvimento"))
        qtd_imp_id = sum(1 for x in lista_ideias if x.get("status") == "✅ Implementada")

        ki1, ki2, ki3 = st.columns(3)
        ki1.metric("Total de Ideias", qtd_total_id, border=True)
        ki2.metric("Pendentes / Em Andamento", qtd_dev_id, border=True)
        ki3.metric("Implementadas", qtd_imp_id, border=True)

        cf_id1, cf_id2, cf_id3 = st.columns([2.1, 0.9, 0.9])
        with cf_id1:
            filtro_status_id = st.radio(
                "Filtrar por Status:",
                ["Todas"] + OPCOES_STATUS_IDEIA,
                horizontal=True,
                key="rad_filtro_status_id",
            )
        with cf_id2:
            filtro_prio_id = st.selectbox(
                "Filtrar por Prioridade:",
                ["Todas"] + OPCOES_PRIORIDADE_IDEIA,
                key="sel_filtro_prio_id",
            )
        with cf_id3:
            autores_existentes = ["Todos"] + sorted({x.get("autor", "Daniel") for x in lista_ideias})
            filtro_autor_id = st.selectbox("Filtrar por Autor:", autores_existentes, key="sel_filtro_autor_id")

        if "editando_ideia_id" not in st.session_state:
            st.session_state["editando_ideia_id"] = None
        if "confirmando_exclusao_ideia_id" not in st.session_state:
            st.session_state["confirmando_exclusao_ideia_id"] = None

        CORES_STATUS_IDEIA = {
            "💡 Nova Ideia": "#4DA6FF",
            "🔍 Em Análise": "#AB47BC",
            "🚧 Em Desenvolvimento": "#FFA726",
            "✅ Implementada": "#26A69A",
            "⏸️ Arquivada": "#8A93A6",
        }

        CORES_PRIORIDADE_IDEIA = {
            "🔴 Prioridade 1": "#EF5350",
            "🟡 Prioridade 2": "#FFD54F",
            "🟢 Prioridade 3": "#26A69A",
        }

        exibidas = 0
        for idx_id, item_id in enumerate(lista_ideias):
            st_atual = item_id.get("status", "💡 Nova Ideia")
            prio_atual = item_id.get("prioridade", "🟡 Prioridade 2")
            aut_atual = item_id.get("autor", "Daniel")
            uid_item = item_id.get("id", str(idx_id))

            if filtro_status_id != "Todas" and st_atual != filtro_status_id:
                continue
            if filtro_prio_id != "Todas" and prio_atual != filtro_prio_id:
                continue
            if filtro_autor_id != "Todos" and aut_atual != filtro_autor_id:
                continue

            exibidas += 1
            cor_badge_id = CORES_STATUS_IDEIA.get(st_atual, "#4DA6FF")
            cor_badge_prio = CORES_PRIORIDADE_IDEIA.get(prio_atual, "#FFD54F")
            desc_html = (
                f"<div style='font-size: 0.90rem; color: #D1D4DC; margin-top: 2px;'>{item_id['descricao']}</div>"
                if item_id.get("descricao")
                else ""
            )

            with st.container(border=True):
                c_txt_id, c_ed_id, c_del_id = st.columns([4.2, 0.75, 0.75])
                with c_txt_id:
                    st.markdown(
                        f"""
                        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
                            <span style="font-size: 1.05rem; font-weight: 700; color: #FAFAFA;">{item_id.get('titulo', '')}</span>
                        </div>
                        {desc_html}
                        <div style="font-size: 0.80rem; color: #8A93A6; margin-top: 5px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                            <span style="background: rgba(255,255,255,0.06); border: 1px solid {cor_badge_id}; color: {cor_badge_id}; padding: 1px 8px; border-radius: 12px; font-size: 0.78rem; font-weight: 600;">
                                {st_atual}
                            </span>
                            <span style="background: rgba(255,255,255,0.06); border: 1px solid {cor_badge_prio}; color: {cor_badge_prio}; padding: 1px 8px; border-radius: 12px; font-size: 0.78rem; font-weight: 600;">
                                {prio_atual}
                            </span>
                            <span>👤 <b>Autor:</b> {aut_atual} &nbsp;•&nbsp; 🕒 {item_id.get('data', '')}</span>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

                with c_ed_id:
                    if st.button("✏️ Editar", key=f"btn_ed_id_{uid_item}", width="stretch"):
                        st.session_state["editando_ideia_id"] = (
                            None if st.session_state["editando_ideia_id"] == uid_item else uid_item
                        )
                        st.session_state["confirmando_exclusao_ideia_id"] = None
                        st.rerun()

                with c_del_id:
                    if st.button("🗑️ Excluir", key=f"btn_del_id_{uid_item}", width="stretch"):
                        st.session_state["confirmando_exclusao_ideia_id"] = (
                            None if st.session_state["confirmando_exclusao_ideia_id"] == uid_item else uid_item
                        )
                        st.session_state["editando_ideia_id"] = None
                        st.rerun()

                # Painel de confirmação antes de excluir definitivamente
                if st.session_state["confirmando_exclusao_ideia_id"] == uid_item:
                    st.warning(f"Confirma a exclusão da ideia?")
                    cf_del1, cf_del2, _ = st.columns([1.1, 1.0, 2.9])
                    with cf_del1:
                        if st.button("✅ Sim, excluir", key=f"conf_del_id_{uid_item}", type="primary", width="stretch"):
                            st.session_state["ideias_app"].pop(idx_id)
                            st.session_state["confirmando_exclusao_ideia_id"] = None
                            if st.session_state["editando_ideia_id"] == uid_item:
                                st.session_state["editando_ideia_id"] = None
                            salvar_estado_supabase()
                            st.toast("Ideia excluída com sucesso.", icon="🗑️")
                            st.rerun()
                    with cf_del2:
                        if st.button("✖️ Cancelar", key=f"canc_del_id_{uid_item}", width="stretch"):
                            st.session_state["confirmando_exclusao_ideia_id"] = None
                            st.rerun()

                # Painel de edição rápida (atualizar prioridade, status, autor, título ou descrição)
                if st.session_state["editando_ideia_id"] == uid_item:
                    st.markdown("---")
                    ei1, ei2, ei3, ei4 = st.columns([2.0, 0.9, 1.0, 1.1])
                    with ei1:
                        novo_tit_id = st.text_input("Título:", value=item_id.get("titulo", ""), key=f"ed_tit_{uid_item}").strip()
                    with ei2:
                        lista_aut_ed = ["Daniel", "Matheus", "Maurício", "Outro"]
                        idx_aut_ed = lista_aut_ed.index(aut_atual) if aut_atual in lista_aut_ed else 0
                        novo_aut_id = st.selectbox("Autor:", lista_aut_ed, index=idx_aut_ed, key=f"ed_aut_{uid_item}")
                    with ei3:
                        idx_pr_ed = OPCOES_PRIORIDADE_IDEIA.index(prio_atual) if prio_atual in OPCOES_PRIORIDADE_IDEIA else 1
                        nova_prio_id = st.selectbox("Prioridade:", OPCOES_PRIORIDADE_IDEIA, index=idx_pr_ed, key=f"ed_pr_{uid_item}")
                    with ei4:
                        idx_st_ed = OPCOES_STATUS_IDEIA.index(st_atual) if st_atual in OPCOES_STATUS_IDEIA else 0
                        novo_st_id = st.selectbox("Status:", OPCOES_STATUS_IDEIA, index=idx_st_ed, key=f"ed_st_{uid_item}")

                    nova_desc_id = st.text_area("Descrição:", value=item_id.get("descricao", ""), height=70, key=f"ed_dsc_{uid_item}").strip()

                    sb_id1, sb_id2, _ = st.columns([1, 1, 3])
                    with sb_id1:
                        if st.button("💾 Salvar Alterações", key=f"sv_id_{uid_item}", type="primary", width="stretch"):
                            if novo_tit_id:
                                st.session_state["ideias_app"][idx_id]["titulo"] = novo_tit_id
                                st.session_state["ideias_app"][idx_id]["autor"] = novo_aut_id
                                st.session_state["ideias_app"][idx_id]["prioridade"] = nova_prio_id
                                st.session_state["ideias_app"][idx_id]["status"] = novo_st_id
                                st.session_state["ideias_app"][idx_id]["descricao"] = nova_desc_id
                                st.session_state["editando_ideia_id"] = None
                                salvar_estado_supabase()
                                st.rerun()
                    with sb_id2:
                        if st.button("✖️ Cancelar", key=f"cn_id_{uid_item}", width="stretch"):
                            st.session_state["editando_ideia_id"] = None
                            st.rerun()

        if exibidas == 0:
            st.info("Nenhuma ideia encontrada com os filtros selecionados.")
        else:
            df_ideias_csv = pd.DataFrame([
                {
                    "Data": x.get("data", ""),
                    "Título": x.get("titulo", ""),
                    "Descrição": x.get("descricao", ""),
                    "Autor": x.get("autor", ""),
                    "Prioridade": x.get("prioridade", "🟡 Prioridade 2"),
                    "Status": x.get("status", ""),
                }
                for x in lista_ideias
            ])
            csv_ideias = df_ideias_csv.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
            st.download_button(
                label="📥 Exportar Ideias em CSV (Excel)",
                data=csv_ideias,
                file_name=f"ideias_terminal_b3_{datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y%m%d')}.csv",
                mime="text/csv",
            )







#########################################################################################################


with aba_guia:
    st.title("ℹ️ Guia de Uso e Critérios Técnicos")
    st.markdown(
        "Esta página documenta o funcionamento de cada seção do aplicativo, "
        "os indicadores calculados e as regras utilizadas nos filtros e varreduras."
    )

    st.divider()

    # 1. Barra Lateral (Watchlist B3)
    st.header(":blue[Painel Lateral (Watchlist B3)]")
    st.markdown(
        fr"""
        * **Lista Interativa de Ativos:** Exibe os **{len(LISTA_CARTEIRA_B3)} ativos líquidos da B3** (incluindo ETFs como `BOVA11` e `SMAL11`) com cotação de fechamento e variação diária. Clicar em qualquer ativo carrega imediatamente seu gráfico na **Aba 1**.
        * **Ordenação Clicável (Estilo TradingView):** Clique diretamente nos títulos das colunas (**Símbolo**, **Preço** ou **Var%**) para alternar entre ordem crescente (`↑`) e decrescente (`↓`).
        * **Carregamento Automático e Horário de Leitura:** Ao abrir o aplicativo, todas as cotações são carregadas automaticamente com registro de data e hora no fuso de Brasília (**🕒 Última leitura**). O botão **🔄 Atualizar Cotações** limpa o cache e sincroniza toda a carteira.
        * **Gerenciar Watchlist B3:** Permite adicionar novos tickers da B3, remover ativos ou restaurar a lista padrão diretamente na sessão, além de exportar o Scanner e a Grade de Opções em **CSV (padrão Excel PT-BR)**.
        """
    )

    st.divider()

    # 2. Abas do Sistema
    st.header(":blue[Estrutura das Abas]")

    col_g1, col_g2 = st.columns(2)

    with col_g1:
        with st.container(border=True):
            st.subheader("📈 Aba 1: GRÁFICO")
            st.markdown(
                r"""
                Focada na análise detalhada de um único ativo:
                * **Controles do Gráfico:** Sincronizado diretamente com o ativo clicado na **Watchlist B3**, permitindo alternar **Timeframe** (`1d` ou `1wk`) e **Período Histórico** (`3mo`, `1y`, `2y` ou `5y`).
                * **Enquadramento OHLC Automático:** Nos períodos longos (`2y` e `5y`) em modo Diário (`1d`), os candles consolidam blocos OHLC reais (`open=first`, `high=max`, `low=min`, `close=last`) para enquadrar todo o histórico na janela sem distorcer máximas, mínimas, médias ou IFR.
                * **Limitações da API (Brapi):** No plano gratuito, períodos acima de **3 meses (`3mo`)** funcionam apenas para `PETR4`, `VALE3`, `ITUB4` e `MGLU3`. Os demais ativos operam em **`3mo`**.
                * **Cards e Gráfico (TradingView):** Exibem fechamento ajustado, variação percentual, **IFR (14)**, candlesticks com seletor de médias (**EMA 17/72**, **EMA 9/21** ou **Ambas**) e subpainel de IFR.
                """
            )

    with col_g2:
        with st.container(border=True):
            st.subheader("🔍 Aba 2: SCANNER")
            st.markdown(
                fr"""
                Exibe a tabela completa dos **{len(LISTA_CARTEIRA_B3)} ativos** da carteira em **3 meses (`1d`)**, já carregada automaticamente na abertura do app:
                * **Filtros Rápidos:** Permite isolar papéis em *Sobrevenda*, *Sobrecompra*, com *Cruzamento recente de Médias* (`9/21` ou `17/72`) ou com *Volume Anormal*.
                * **Ordenação Padrão:** A tabela inicia ordenada do **menor IFR para o maior**, destacando primeiro os ativos mais descontados.
                * **Atualização:** Utilize o botão **🔄 Atualizar Cotações** na barra lateral para renovar os dados.
                """
            )

    col_g3, col_g4 = st.columns(2)

    with col_g3:
        with st.container(border=True):
            st.subheader("🗂️ Aba 3: MULTI-GRÁFICOS")
            st.markdown(
                fr"""
                Apresenta uma grade visual limpa (**3 gráficos por linha**) com os **{len(LISTA_CARTEIRA_B3)} ativos** no período fixo de **3 meses** e timeframe **Diário (`1d`)**:
                * **Cabeçalho de cada Card:** Mostra o código do ativo, preço de fechamento, **variação percentual diária** e o valor atual do **IFR (14)** destacado em cor quando atinge extremos.
                * **Controles:** Permite filtrar por zonas de IFR (*Sobrevenda*, *Sobrecompra* ou *Extremos*) e ordenar os gráficos por *Ordem Alfabética*, *Maior Alta*, *Maior Queda* ou *Menor IFR*.
                """
            )

    with col_g4:
        with st.container(border=True):
            st.subheader("🌐 Aba 4: MERCADO")
            st.markdown(
                r"""
                Painel macroeconômico e de benchmarks globais:
                * **Juros & Inflação (Banco Central):** Exibe **Selic Meta**, **CDI Anualizado**, **IPCA acumulado em 12 meses** e o **Juro Real (CDI − IPCA)** via Equação de Fisher.
                * **Câmbio & Commodities:** Acompanha **Dólar (USD/BRL)**, **Euro (EUR/BRL)**, **Ouro Spot**, **Petróleo Brent (US$/barril)** e **Bitcoin (`BTC/BRL`)**.
                * **Gráficos de Referência:** Exibe **Ibovespa (`BOVA11`)**, **S&P 500 (`IVVB11`)**, **Ouro B3 (`GOLD11`)** e a curva histórica da **Taxa DI / CDI (720 dias)**.
                * **Variação Diária da Watchlist B3:** Ordenado da maior variação negativa à maior positiva (Escala de cores TradingView **`-4,25%` a `+4,25%`**), com alternância entre *Colunas Verticais*, *Barras Horizontais* e *Heatmap*.
                """
            )

    col_g5, col_g6 = st.columns(2)

    with col_g5:
        with st.container(border=True):
            st.subheader("📰 Aba 5: NOTÍCIAS")
            st.markdown(
                r"""
                Feed integrado de manchetes financeiras via **Google News RSS** (com cache de **15 minutos**):
                * **Ativo Selecionado:** Exibe as notícias mais recentes dos **últimos 7 dias** referentes ao papel escolhido (já sincronizado com a Watchlist).
                * **Panorama Ibovespa:** Traz as manchetes das **últimas 24 horas** sobre o Ibovespa, B3 e câmbio, ordenadas da mais recente para a mais antiga.
                """
            )

    with col_g6:
        with st.container(border=True):
            st.subheader("🔔 Aba 6: ALERTAS")
            st.markdown(
                r"""
                Central de monitoramento e sinalização automática na Watchlist:
                * **Destaques na Watchlist:** Exibe ícones diretamente nos ativos sinalizados (`🎯` Alvo de Preço, `🟢` Sobrevenda, `🔴` Sobrecompra, `⚡` Cruzamento de EMA e `🔥` Volume Anormal).
                * **Regras & Preços-Alvo:** Permite ajustar os limites de IFR/Volume e cadastrar alertas personalizados em **R$** com seleção direta para o gráfico.
                """
            )

    with st.container(border=True):
        st.subheader("🎯 Aba 7: OPÇÕES")
        st.markdown(
            r"""
            Bancada completa para estruturação, rolagem e gestão de **Venda Coberta de Put (Cash-Secured Put)**:
            * **Simulador Determinístico & Gráfico de Payoff:** Permite informar o **código B3, o strike e o prêmio negociado**, calculando **Crédito Líquido**, **Taxa no período e anualizada (`% a.a.`)**, **Caixa/Garantia necessária**, **Breakeven real** e **Distância Spot → Strike**, exibindo a curva de resultado no vencimento com marcadores de **Breakeven**, **Strike** e **Spot**.
            * **Simulador de Rolagem de Put:** Calcula o **crédito ou débito líquido** ao recomprar a Put atual e rolar para o próximo vencimento, mostrando o **Novo Breakeven Acumulado** e a taxa anualizada sobre o prazo extra.
            * **Carteira de Puts Vendidas & Integração Gráfica:** Registra, edita e encerra operações em andamento com monitoramento de **distância até o exercício**, **breakeven**, **garantia comprometida** e exibição automática das linhas de **Strike (`st`)** e **Breakeven (`be`)** nas abas **📈 GRÁFICO** e **🗂️ MULTI-GRÁFICOS**.
            * **Radar de Candidatas:** Lista os ativos mais descontados da carteira (menor IFR) para facilitar a escolha de oportunidades.
            """
        )


    with st.container(border=True):
        st.subheader("🏛️ Aba 8: FUNDAMENTOS")
        st.markdown(
            r"""
            Painel de análise fundamentalista sincronizado com a **Watchlist B3** (com busca prioritária na **Brapi API** e contingência automática via **Yahoo Finance**):
            * **Perfil Corporativo:** Exibe nome completo da companhia, setor, segmento de atuação, link institucional/RI, resumo do modelo de negócio e selo da fonte de dados (`Brapi API` ou `Yahoo Finance`).
            * **Pilares de Indicadores:** Organiza os múltiplos em quatro blocos — **Valuation & Preço Justo** (`P/L`, `P/VP`, `EV/EBITDA`, `Valor de Mercado`), **Rentabilidade & Proventos** (`ROE`, `Margem Líquida`, `Dividend Yield 12M`, `Preço Justo de Graham`), **Saúde Financeira** (`Dívida Líquida / EBITDA`, `Liquidez Corrente`, `Caixa Total`, `Dívida Bruta`) e **Crescimento Histórico (`CAGR` de Receita e Lucro Líquido)**.
            * **Evolução Histórica (Gráficos & Tabela):** Apresenta o gráfico combinado da **DRE Anual** (**Receita Líquida** e **Lucro Líquido** em `R$ Bi` com linha sobreposta de **Margem Líquida %**), a tabela detalhada dos últimos **Dividendos e JCP** pagos (`Data Pagamento`, `Data COM`, `Valor/Ação` e `Yield`) e o **gráfico de proventos acumulados por ano**.
            * **Comparativo da Watchlist:** Permite carregar lado a lado os múltiplos e CAGRs de todas as ações da carteira (excluindo ETFs) com exportação em **CSV**.
            """
        )



    with st.container(border=True):
        st.subheader("💡 Aba 9: IDEIAS")
        st.markdown(
            r"""
            Banco de ideias e roadmap colaborativo sincronizado em tempo real com a nuvem (**Supabase**):
            * **Cadastro & Rastreamento:** Permite registrar sugestões de melhorias com **Título**, **Descrição**, **Autor** e **Status de Implementação** (`💡 Nova Ideia`, `🔍 Em Análise`, `🚧 Em Desenvolvimento`, `✅ Implementada`, `⏸️ Arquivada`).
            * **Filtros, Edição & Exportação:** Conta com indicadores de progresso, filtros combinados por status e autor, edição rápida inline e exportação completa em **CSV**.
            """
        )




    st.divider()

    # 3. Metodologia dos Indicadores
    st.header(":blue[Critérios e Metodologia dos Indicadores]")

    st.markdown(
        r"""

        | Indicador / Regra | Parâmetros e Fórmula | Critério de Sinalização |
        | :--- | :--- | :--- |
        | **Preços Ajustados** | Fator `adjustedClose / close` aplicado sobre Abertura, Máxima, Mínima e Fechamento. | Corrige distorções históricas causadas por dividendos, JCP e desdobramentos. |
        | **IFR / RSI (14)** | Média Móvel Exponencial de Wilder (`alpha = 1/14`) sobre ganhos e perdas de 14 períodos. | **≤ 30:** Sobrevenda (Verde) \| **≥ 70:** Sobrecompra (Vermelho) \| **30 a 70:** Zona Neutra. |
        | **Cruzamento EMA 9/21** | Médias Móveis Exponenciais de **9** e **21** períodos verificadas nos **últimos 3 pregões**. | **🟢 Cruzou p/ Cima:** EMA 9 superou a EMA 21 \| **🔴 Cruzou p/ Baixo:** EMA 9 perdeu a EMA 21. |
        | **Cruzamento EMA 17/72** | Médias Móveis Exponenciais de **17** e **72** períodos verificadas nos **últimos 3 pregões**. | **🟢 Cruzou p/ Cima:** EMA 17 superou a EMA 72 \| **🔴 Cruzou p/ Baixo:** EMA 17 perdeu a EMA 72. |
        | **Volume Relativo** | Comparação entre o volume financeiro do último pregão e a **Média Móvel Simples de 20 dias (MM20)**. | **🔥 Alerta de Volume:** Sinalizado quando o volume do dia é **≥ 150%** da média de 20 dias. |
        | **Juro Real (Fisher)** | `((1 + CDI) / (1 + IPCA_12M) - 1) × 100` com séries oficiais do Banco Central (SGS). | Mede o retorno real anualizado acima da inflação acumulada nos últimos 12 meses. |
        | **Taxa Anualizada (Put)** | `((1 + Prêmio / Strike) ^ (252 / dias_úteis) − 1) × 100` sobre o vencimento da B3 (3ª sexta-feira). | Projeta o rendimento da venda da Put em base anual composta para comparar com a Selic/CDI. |
        | **P/L e P/VP** | `Cotação / LPA` (Lucro por Ação 12M) e `Cotação / VPA` (Valor Patrimonial por Ação). | Avaliam quantos anos de lucro ou quanto do patrimônio líquido o mercado paga pela ação. |
        | **Preço Justo (Graham)** | Fórmula clássica de Benjamin Graham: `√(22,5 × LPA × VPA)` (calculada apenas se `LPA > 0` e `VPA > 0`). | Estima um teto conservador de valor intrínseco para empresas lucrativas e com patrimônio positivo. |
        | **ROE e Margem Líquida** | `Lucro Líquido / Patrimônio Líquido` (`returnOnEquity`) e `Lucro Líquido / Receita Líquida` (`profitMargins`). | Medem a eficiência na geração de retorno sobre o capital próprio e a conversão de vendas em lucro. |
        | **Dívida Líquida / EBITDA** | `(Dívida Bruta Total − Caixa Total) / EBITDA` (`totalDebt`, `totalCash`, `ebitda`). | Indica quantos anos de geração operacional de caixa (EBITDA) seriam necessários para quitar a dívida líquida. |
        | **CAGR Receita e Lucro** | `((Valor Final / Valor Inicial) ^ (1 / n) − 1) × 100` sobre a DRE anual (`incomeStatementHistory`). | Mede a taxa composta de crescimento anual da receita e do lucro líquido (exibido apenas quando bases `> 0`). |
        | **Variação Diária & Mapa de Calor** | Ordenado da maior variação negativa à maior positiva (Escala de cores TradingView **`-4,25%` a `+4,25%`**). | **Vermelho (`≤ -4,25%`):** Queda forte \| **Cinza (`0%`):** Estabilidade \| **Verde (`≥ +4,25%`):** Alta forte (saturação travada nos extremos). |
        """
    )

    st.info(
        "**Aviso Legal:** Esta ferramenta tem caráter exclusivamente educacional e informativo para apoio à análise gráfica, não constituindo recomendação de compra ou venda de ativos mobiliários."
    )

    st.markdown(
        '<div style="text-align: center; font-style: italic; color: #8A93A6; font-size: 0.85rem; margin-top: 8px;">'
        'Desenvolvedor: Daniel &nbsp;-•-&nbsp; Colaboradores: Matheus e Maurício'
        '</div>',
        unsafe_allow_html=True,
    )
