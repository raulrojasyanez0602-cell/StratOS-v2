# ============================================================================
# data_loader.py — Descarga de klines desde Binance (API publica)
# Usa data-api.binance.vision (endpoint sin restricciones geograficas)
# ============================================================================
import time
import requests
import pandas as pd
from datetime import datetime, timezone
from typing import Optional


# Endpoint publico de datos de Binance, sin restriccion geografica
API_BASE = "https://data-api.binance.vision/api/v3/klines"

TF_MS = {
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


def descargar_klines(
    symbol: str,
    interval: str,
    limit: int = 100,
    timeout: int = 20,
) -> Optional[pd.DataFrame]:
    """Descarga las ultimas `limit` velas cerradas."""
    if interval not in TF_MS:
        raise ValueError(f"Timeframe no soportado: {interval}. Usar: {list(TF_MS.keys())}")

    try:
        params = {
            "symbol": symbol,
            "interval": interval,
            "limit": limit + 1,
        }
        r = requests.get(API_BASE, params=params, timeout=timeout)
        r.raise_for_status()
        data = r.json()

        if not data or len(data) < 2:
            return None

        df = pd.DataFrame(data, columns=[
            "timestamp", "open", "high", "low", "close", "volume",
            "close_time", "qav", "trades", "tbb", "tbq", "ignore"
        ])
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()

        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)

        # Descartar la ultima vela (aun en formacion)
        df = df.iloc[:-1].reset_index(drop=True)
        return df

    except Exception as e:
        print(f"[data_loader] Error {symbol} {interval}: {e}")
        return None


def _a_milisegundos(valor) -> int:
    """Convierte datetime/ISO/ms a milisegundos UTC."""
    if isinstance(valor, (int, float)):
        return int(valor)

    ts = pd.Timestamp(valor)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    return int(ts.timestamp() * 1000)


def descargar_klines_rango(
    symbol: str,
    interval: str,
    start_time,
    end_time=None,
    timeout: int = 20,
) -> Optional[pd.DataFrame]:
    """
    Descarga todas las velas cerradas entre start_time y end_time.
    Pagina de a 1000 velas y descarta la vela que aun esta en formacion.
    """
    if interval not in TF_MS:
        raise ValueError(f"Timeframe no soportado: {interval}. Usar: {list(TF_MS.keys())}")

    tf_ms = TF_MS[interval]
    inicio = _a_milisegundos(start_time)
    fin = _a_milisegundos(end_time) if end_time else int(
        datetime.now(timezone.utc).timestamp() * 1000
    )

    todas = []
    cursor = inicio

    while cursor <= fin:
        try:
            params = {
                "symbol": symbol,
                "interval": interval,
                "startTime": cursor,
                "endTime": fin,
                "limit": 1000,
            }
            r = requests.get(API_BASE, params=params, timeout=timeout)
            r.raise_for_status()
            data = r.json()

            if not data:
                break

            todas.extend(data)
            siguiente = int(data[-1][0]) + tf_ms
            if siguiente <= cursor:
                break
            cursor = siguiente

            if len(data) < 1000:
                break

            time.sleep(0.05)

        except Exception as e:
            print(f"[data_loader] Error rango {symbol} {interval}: {e}")
            break

    if not todas:
        return None

    df = pd.DataFrame(todas, columns=[
        "timestamp", "open", "high", "low", "close", "volume",
        "close_time", "qav", "trades", "tbb", "tbq", "ignore"
    ])
    df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)

    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    df = df.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)

    # Descartar cualquier vela que todavia no haya cerrado
    ahora = pd.Timestamp.now(tz="UTC")
    df = df[df["timestamp"] + pd.Timedelta(milliseconds=tf_ms) <= ahora]
    df = df.reset_index(drop=True)

    return df if len(df) else None


def descargar_historico(
    symbol: str,
    interval: str,
    anos: float = 1.0,
    timeout: int = 20,
) -> Optional[pd.DataFrame]:
    """Descarga años de historia con paginacion (para backtests)."""
    if interval not in TF_MS:
        raise ValueError(f"Timeframe no soportado: {interval}")

    tf_ms = TF_MS[interval]
    fin = int(datetime.now(timezone.utc).timestamp() * 1000)
    inicio = fin - int(anos * 365 * 24 * 3600 * 1000)

    todas = []
    cursor = inicio

    while cursor < fin:
        try:
            params = {
                "symbol": symbol,
                "interval": interval,
                "startTime": cursor,
                "limit": 1000,
            }
            r = requests.get(API_BASE, params=params, timeout=timeout)
            r.raise_for_status()
            data = r.json()

            if not data:
                break

            todas.extend(data)
            cursor = data[-1][0] + tf_ms
            time.sleep(0.1)

        except Exception as e:
            print(f"[data_loader] Error en pagina: {e}")
            break

    if not todas:
        return None

    df = pd.DataFrame(todas, columns=[
        "timestamp", "open", "high", "low", "close", "volume",
        "close_time", "qav", "trades", "tbb", "tbq", "ignore"
    ])
    df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)

    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    df = df.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    return df