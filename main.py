import sys
import yaml
import pandas as pd
from datetime import datetime, timezone
from dotenv import load_dotenv

# Cargar .env antes de importar modulos que leen variables de entorno
load_dotenv()

from core.data_loader import TF_MS, descargar_klines, descargar_klines_rango
from core.strategies import preparar_df, detectar_senal, calcular_tp_sl
from execution import trade_store
from execution.webhook_sender import enviar_entrada, enviar_cierre


# ============================================================================
# UTILIDADES
# ============================================================================
def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{ts}] {msg}")


def cargar_config(path: str = "config/bots.yaml") -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _parse_ts(valor):
    """Convierte un timestamp ISO/fecha a pandas.Timestamp UTC."""
    if not valor:
        return None
    try:
        ts = pd.Timestamp(valor)
    except (ValueError, TypeError):
        return None
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def to_iso(ts) -> str:
    """Convierte un timestamp a ISO UTC."""
    if hasattr(ts, "isoformat"):
        return ts.isoformat()
    return str(ts)


# ============================================================================
# FASE 1: CERRAR POSICIONES QUE TOCARON TP/SL
# ============================================================================
def _time_stop_bars_de(pos: dict):
    """Lee time_stop_bars del trade o de la config del bot (config/bots.yaml)."""
    propio = pos.get("time_stop_bars")
    if propio is not None:
        try:
            return int(propio)
        except (TypeError, ValueError):
            return None

    bot_id = pos.get("bot_id")
    if not bot_id:
        return None

    try:
        config = cargar_config()
    except Exception as e:
        log(f"  -> no se pudo leer config para {bot_id}: {e}")
        return None

    for bot in config.get("bots", []) or []:
        if bot.get("id") != bot_id:
            continue
        valor = bot.get("time_stop_bars")
        if valor is None:
            return None
        try:
            return int(valor)
        except (TypeError, ValueError):
            log(f"  -> time_stop_bars invalido para {bot_id}: {valor}")
            return None

    return None


def evaluar_salida(pos: dict) -> dict:
    """
    Descarga las velas cerradas desde la vela posterior a la entrada y
    devuelve la primera salida por TP, SL o TIME_STOP.

    La vela de entrada se excluye: se entra al cierre de esa vela, por lo
    que su high/low son anteriores a la compra. Si se alcanza time_stop_bars
    sin tocar TP ni SL, se cierra al close de esa vela.
    """
    lado = str(pos.get("accion") or pos.get("lado") or pos.get("tipo") or "").upper()
    if lado != "LONG":
        # Solo operamos LONG por ahora
        return None

    tp_raw = pos.get("tp", pos.get("tp_price"))
    sl_raw = pos.get("sl", pos.get("sl_price"))
    if tp_raw is None or sl_raw is None:
        log(f"  -> {pos.get('id')} sin TP/SL definidos, no se puede evaluar")
        return None

    tp, sl = float(tp_raw), float(sl_raw)
    timeframe = pos.get("timeframe")
    tf_ms = TF_MS.get(timeframe)
    if tf_ms is None:
        log(f"  -> {pos.get('id')} timeframe invalido: {timeframe}")
        return None

    entrada_ts = None
    for clave in ("bar_close_time", "timestamp", "fecha"):
        entrada_ts = _parse_ts(pos.get(clave))
        if entrada_ts is not None:
            break
    if entrada_ts is None:
        log(f"  -> {pos.get('id')} sin timestamp de entrada valido")
        return None

    # Primera vela evaluable = vela de entrada + 1 timeframe
    desde = entrada_ts + pd.Timedelta(milliseconds=tf_ms)
    df = descargar_klines_rango(pos["simbolo"], timeframe, desde)
    if df is None or len(df) == 0:
        return None

    time_stop_bars = _time_stop_bars_de(pos)

    for velas_pasadas, (_, k) in enumerate(df.iterrows(), start=1):
        high, low = float(k["high"]), float(k["low"])

        toco_tp = high >= tp
        toco_sl = low <= sl

        if not toco_tp and not toco_sl:
            if time_stop_bars and time_stop_bars > 0 and velas_pasadas >= time_stop_bars:
                return {
                    "precio": float(k["close"]),
                    "exec_type": "TIME_STOP",
                    "vela": to_iso(k["timestamp"]),
                }
            continue

        vela = to_iso(k["timestamp"])

        if toco_tp and toco_sl:
            # Sin datos intravela no se puede saber el orden exacto.
            # Proxy conservador: vela alcista -> low primero (SL).
            vela_alcista = float(k["close"]) > float(k["open"])
            if vela_alcista:
                return {"precio": sl, "exec_type": "AMBIGUOUS_SL", "vela": vela}
            return {"precio": tp, "exec_type": "AMBIGUOUS_TP", "vela": vela}

        if toco_tp:
            return {"precio": tp, "exec_type": "INTRA_CANDLE_TP", "vela": vela}
        return {"precio": sl, "exec_type": "INTRA_CANDLE_SL", "vela": vela}

    return None


def cerrar_posiciones_abiertas() -> int:
    """Lee trades.json y cierra las posiciones ABIERTO que tocaron TP/SL."""
    posiciones = trade_store.obtener_posiciones_abiertas()
    cerradas = 0

    for pos in posiciones:
        trade_id = pos.get("id") or pos.get("trade_id")
        if not trade_id:
            log("  -> posicion sin id, se omite")
            continue

        salida = evaluar_salida(pos)
        if salida:
            log(f"  -> {trade_id} ({pos.get('simbolo')}) toco "
                f"{salida['exec_type']} @ {salida['precio']} "
                f"(vela {salida.get('vela')})")
            enviar_cierre(trade_id, salida["precio"], salida["exec_type"])
            cerradas += 1
        else:
            log(f"  -> {trade_id} ({pos.get('simbolo')}) sigue abierta")

    return cerradas


# ============================================================================
# FASE 2: EVALUAR NUEVAS ENTRADAS
# ============================================================================
def pasa_caps(posiciones_abiertas: list, symbol: str, cfg: dict) -> tuple[bool, str]:
    """Verifica cap global y cap por simbolo. Devuelve (ok, razon)."""
    cap_global = cfg.get("cap_global", 3)
    cap_simbolo = cfg.get("cap_por_simbolo", 1)

    abiertas = [
        p for p in posiciones_abiertas
        if str(p.get("estado", "ABIERTO")).upper() == "ABIERTO"
    ]

    if len(abiertas) >= cap_global:
        return False, "cap_global"

    mismo_simbolo = sum(1 for p in abiertas if p.get("simbolo") == symbol)
    if mismo_simbolo >= cap_simbolo:
        return False, "cap_simbolo"

    return True, ""


def bot_tiene_posicion_abierta(posiciones: list, bot_id: str, symbol: str) -> bool:
    """True si ese bot ya tiene un trade ABIERTO en ese simbolo."""
    return any(
        str(p.get("estado", "ABIERTO")).upper() == "ABIERTO"
        and p.get("bot_id") == bot_id
        and p.get("simbolo") == symbol
        for p in posiciones
    )


def evaluar_bot(bot: dict) -> dict:
    """Descarga klines, prepara indicadores y detecta senal."""
    df = descargar_klines(bot["symbol"], bot["timeframe"], limit=800)
    if df is None or len(df) < 100:
        log(f"  {bot['id']}: datos insuficientes ({len(df) if df is not None else 0} velas)")
        return None

    df = preparar_df(bot, df)
    signal = detectar_senal(bot, df)

    precio = float(df["close"].iloc[-1])
    bar_close = to_iso(df["timestamp"].iloc[-1])

    return {
        "signal": signal,
        "df": df,
        "precio": precio,
        "bar_close": bar_close,
    }


def procesar_entrada(bot: dict, evaluacion: dict, posiciones: list, cfg: dict):
    """Intenta abrir una nueva posicion segun el resultado de la evaluacion."""
    signal = evaluacion["signal"]
    precio = evaluacion["precio"]

    if signal == "HOLD":
        return None

    # Verificar caps
    ok, razon = pasa_caps(posiciones, bot["symbol"], cfg)
    if not ok:
        log(f"    bloqueado por {razon}")
        return None

    # Calcular TP/SL
    tp, sl = calcular_tp_sl(bot, evaluacion["df"], precio)
    if tp is None or sl is None:
        log("    no se pudo calcular TP/SL (ATR insuficiente o TP invalido)")
        return None

    # Registrar en trades.json
    log(f"    ENTRANDO LONG @ {precio:.4f} | TP {tp} | SL {sl:.4f}")
    nuevo_trade = enviar_entrada(
        bot_id=bot["id"],
        symbol=bot["symbol"],
        timeframe=bot["timeframe"],
        action="LONG",
        precio=precio,
        tp_price=tp,
        sl_price=sl,
        bar_close_time=evaluacion["bar_close"],
        estrategia=bot.get("strategy", bot["id"]),
    )
    return nuevo_trade


# ============================================================================
# CICLO PRINCIPAL
# ============================================================================
def run_stratOS():
    log("=" * 70)
    log("  stratOS engine — ciclo iniciado")
    log("=" * 70)

    # Cargar config
    try:
        config = cargar_config()
    except Exception as e:
        log(f"ERROR cargando config: {e}")
        return 1

    bots = config.get("bots", [])
    cfg_webhook = config.get("webhook", {})
    log(f"  Config cargada: {len(bots)} bots")

    # ========================================================================
    # FASE 1: Cerrar posiciones que tocaron TP/SL (fuente: trades.json)
    # ========================================================================
    log("")
    log("[FASE 1] Revisando salidas...")
    posiciones = trade_store.obtener_posiciones_abiertas()
    log(f"  Posiciones abiertas en trades.json: {len(posiciones)}")

    if posiciones:
        cerradas = cerrar_posiciones_abiertas()
        log(f"  Cerradas: {cerradas}")

        # Releer posiciones (por si algunas se cerraron)
        posiciones = trade_store.obtener_posiciones_abiertas()

    # ========================================================================
    # FASE 2: Evaluar nuevas entradas
    # ========================================================================
    log("")
    log("[FASE 2] Evaluando entradas...")

    entradas_nuevas = 0
    for bot in bots:
        if not bot.get("enabled", True):
            log(f"  {bot['id']}: disabled")
            continue

        # No abrir otra posicion si este bot ya tiene una ABIERTA en el simbolo
        if bot_tiene_posicion_abierta(posiciones, bot["id"], bot["symbol"]):
            log(f"  {bot['id']}: ya tiene posicion ABIERTA en {bot['symbol']}, se omite")
            continue

        log(f"  {bot['id']} ({bot['symbol']} {bot['timeframe']}):")

        evaluacion = evaluar_bot(bot)
        if evaluacion is None:
            continue

        signal = evaluacion["signal"]
        precio = evaluacion["precio"]
        log(f"    {signal} @ {precio:.4f}")

        if signal == "LONG":
            nuevo_trade = procesar_entrada(bot, evaluacion, posiciones, cfg_webhook)
            if nuevo_trade:
                entradas_nuevas += 1
                # Agregar la posicion real para que el siguiente bot respete los caps
                posiciones.append(nuevo_trade)

    # ========================================================================
    # RESUMEN
    # ========================================================================
    log("")
    log("=" * 70)
    log(f"  Ciclo finalizado | Nuevas entradas: {entradas_nuevas}")
    log("=" * 70)
    return 0


# ============================================================================
# ENTRY POINT
# ============================================================================
if __name__ == "__main__":
    sys.exit(run_stratOS())