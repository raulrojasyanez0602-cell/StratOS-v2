# ============================================================================
# webhook_sender.py — Registro de entradas/cierres en trades.json
# ============================================================================
import os
from datetime import datetime, timezone

from execution import trade_store

JSON_FILE = trade_store.TRADES_FILE
CAPITAL_INICIAL = float(os.getenv("CAPITAL_INICIAL", "650.0"))
COMISION_PCT = float(os.getenv("COMISION_PCT", "0.0018"))
NOCIONAL_PCT = float(os.getenv("NOCIONAL_PCT", "0.30"))


def _leer_json():
    """Compatibilidad: devuelve la lista de trades del archivo."""
    return trade_store.cargar_trades()


def _guardar_json(trades):
    """Compatibilidad: guarda la lista de trades con indent=4."""
    trade_store.guardar_trades(trades)


def enviar_entrada(
    bot_id,
    symbol,
    timeframe,
    action,
    precio,
    tp_price,
    sl_price,
    bar_close_time,
    estrategia=None,
):
    trades = _leer_json()

    # 1. Calculamos el PnL acumulado y el balance actual
    pnl_acum = sum(
        t.get("pnl_neto", 0.0) for t in trades
        if str(t.get("estado", "")).upper() == "CERRADO"
    )
    balance_actual = CAPITAL_INICIAL + pnl_acum

    # 2. Calculamos el nocional dinamico (30% del balance actual)
    nocional = round(balance_actual * NOCIONAL_PCT, 2)
    cantidad = round(nocional / precio, 8) if precio else 0.0

    # 3. Guardamos TODOS los datos necesarios para calcular el PnL al cerrar
    nuevo_trade = trade_store.registrar_trade(
        simbolo=symbol,
        lado=action,
        precio=precio,
        cantidad=cantidad,
        timestamp=bar_close_time,
        estrategia=estrategia or bot_id,
        bot_id=bot_id,
        timeframe=timeframe,
        tp=tp_price,
        sl=sl_price,
        nocional=nocional,
        estado="ABIERTO",
        bar_close_time=bar_close_time,
    )

    print(f"  [ENTRADA] Guardada en JSON: {nuevo_trade['id']} (Nocional: ${nocional})")
    return nuevo_trade


def enviar_cierre(trade_id, exit_price, exec_type):
    trade = trade_store.obtener_trade(trade_id)
    if trade is None:
        print(f"  [CIERRE] Trade {trade_id} no existe en trades.json")
        return None

    # 4. Extraemos los datos que guardamos en la entrada
    precio_entrada = trade.get("precio_entrada", exit_price)
    nocional = trade.get("nocional", 195.0)  # fallback por si acaso
    accion = trade.get("accion", "LONG")

    # 5. Matematica real del PnL
    if precio_entrada and precio_entrada > 0:
        if accion == "LONG":
            pnl_bruto = nocional * (exit_price - precio_entrada) / precio_entrada
        else:  # SHORT
            pnl_bruto = nocional * (precio_entrada - exit_price) / precio_entrada

        comision = nocional * COMISION_PCT
        pnl_neto = round(pnl_bruto - comision, 2)
    else:
        pnl_neto = 0.0

    actualizado = trade_store.actualizar_trade(
        trade["id"],
        {
            "precio_salida": exit_price,
            "pnl_neto": pnl_neto,
            "estado": "CERRADO",
            "execution_type": exec_type,
            "fecha_cierre": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    )

    print(f"  [CIERRE] Trade {trade['id']} cerrado con PnL real: {pnl_neto}")
    return actualizado
