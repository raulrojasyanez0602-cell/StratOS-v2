# ============================================================================
# trade_store.py — Persistencia de trades en trades.json (raiz del repositorio)
# ============================================================================
import hashlib
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Optional

# Este archivo vive en execution/, por lo que la raiz del repo es el directorio
# padre. Usamos una ruta absoluta para que funcione sin importar el cwd.
RAIZ_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADES_FILE = os.path.join(RAIZ_REPO, "trades.json")


def _ahora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cargar_trades(path: str = TRADES_FILE) -> list:
    """Lee trades.json. Si no existe, esta vacio o corrupto, devuelve []."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            trades = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []
    return trades if isinstance(trades, list) else []


def obtener_posiciones_abiertas() -> list:
    """Devuelve solo los trades cuyo estado sea ABIERTO."""
    return [
        t for t in cargar_trades()
        if str(t.get("estado", "")).upper() == "ABIERTO"
    ]


def guardar_trades(trades: list, path: str = TRADES_FILE) -> None:
    """Guarda la lista con json.dump(indent=4) usando escritura atomica."""
    directorio = os.path.dirname(os.path.abspath(path))
    os.makedirs(directorio, exist_ok=True)

    fd, tmp = tempfile.mkstemp(prefix=".trades-", suffix=".json", dir=directorio)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(trades, f, indent=4, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _generar_id(trades: list, bot_id: Optional[str], simbolo: str,
                lado: str, timestamp: str, precio: float) -> str:
    """Genera un ID unico. Mantiene el formato {bot_id}-{ms} de Render y solo
    agrega un hash corto si ya existe otro trade con ese mismo milisegundo."""
    prefijo = (bot_id or simbolo or "trade").replace(" ", "_")
    base = f"{prefijo}-{int(time.time() * 1000)}"
    ids_existentes = {str(t.get("id")) for t in trades}

    if base not in ids_existentes:
        return base

    huella = hashlib.sha256(
        f"{base}|{simbolo}|{lado}|{timestamp}|{precio}".encode("utf-8")
    ).hexdigest()[:8]
    return f"{base}-{huella}"


def registrar_trade(
    simbolo: str,
    lado: str,
    precio: float,
    cantidad: float = 0.0,
    timestamp: Optional[str] = None,
    estrategia: Optional[str] = None,
    *,
    bot_id: Optional[str] = None,
    timeframe: Optional[str] = None,
    tp: Optional[float] = None,
    sl: Optional[float] = None,
    nocional: Optional[float] = None,
    pnl_neto: float = 0.0,
    estado: str = "ABIERTO",
    trade_id: Optional[str] = None,
    bar_close_time: Optional[str] = None,
    **extra: Any,
) -> dict:
    """Agrega un trade ejecutado a trades.json y devuelve el registro.

    Si el ID ya existe no se duplica: se devuelve el trade existente.
    Los campos extra se guardan tal cual, para no perder informacion nueva.
    """
    trades = cargar_trades()

    if trade_id:
        for t in trades:
            if str(t.get("id")) == str(trade_id):
                return t
        nuevo_id = str(trade_id)
    else:
        nuevo_id = _generar_id(
            trades, bot_id, simbolo, lado, timestamp or _ahora_utc(), precio
        )

    lado_normalizado = (lado or "").upper()
    nocional_final = (
        round(float(precio) * float(cantidad), 2)
        if nocional is None
        else nocional
    )

    registro = {
        "id": nuevo_id,
        "bot_id": bot_id,
        "estrategia": estrategia,
        "simbolo": simbolo,
        "lado": lado_normalizado,
        "accion": lado_normalizado,
        "timeframe": timeframe,
        "precio_entrada": precio,
        "precio_salida": None,
        "cantidad": cantidad,
        "nocional": nocional_final,
        "tp": tp,
        "sl": sl,
        "pnl_neto": pnl_neto,
        "estado": estado.upper(),
        "timestamp": timestamp or _ahora_utc(),
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "bar_close_time": bar_close_time,
        "execution_type": None,
    }
    registro.update(extra)

    trades.append(registro)
    guardar_trades(trades)
    return registro


def buscar_trade(trades: list, trade_id: str) -> Optional[dict]:
    """Busca por ID exacto. Si no aparece, intenta emparejar un trade abierto
    del mismo bot (compatibilidad con IDs historicos)."""
    for t in trades:
        if str(t.get("id")) == str(trade_id):
            return t

    abiertos = [t for t in trades if str(t.get("estado")).upper() == "ABIERTO"]
    if not abiertos:
        return None

    if len(abiertos) == 1:
        return abiertos[0]

    # IDs historicos con formato "{bot_id}-{timestamp_ms}"
    prefijo = str(trade_id).rsplit("-", 1)[0] if "-" in str(trade_id) else str(trade_id)
    candidatos = [t for t in abiertos if str(t.get("bot_id")) == prefijo]
    return candidatos[-1] if len(candidatos) == 1 else None


def obtener_trade(trade_id: str) -> Optional[dict]:
    """Devuelve el trade que corresponde a trade_id, o None."""
    return buscar_trade(cargar_trades(), trade_id)


def actualizar_trade(trade_id: str, cambios: dict) -> Optional[dict]:
    """Actualiza un trade existente por ID y guarda el archivo."""
    trades = cargar_trades()
    trade = buscar_trade(trades, trade_id)
    if trade is None:
        return None

    trade.update(cambios)
    guardar_trades(trades)
    return trade
