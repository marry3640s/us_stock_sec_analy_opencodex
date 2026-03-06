from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time
from typing import Any


class IBKRTWSClient:
    """
    Interactive Brokers TWS/Gateway Socket API client for snapshot prices.

    Requires:
    - TWS or IB Gateway running with API enabled.
    - Python package: ibapi
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 4001,
        client_id: int = 121,
        timeout: float = 8.0,
        workers: int = 4,
        batch_size: int = 80,
        verbose: bool = True,
    ):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.timeout = timeout
        self.workers = max(1, int(workers))
        self.batch_size = max(1, int(batch_size))
        self.verbose = verbose

    def _fetch_prices_single_connection(self, tickers: list[str], client_id: int) -> dict[str, float]:
        try:
            from ibapi.client import EClient  # type: ignore
            from ibapi.contract import Contract  # type: ignore
            from ibapi.wrapper import EWrapper  # type: ignore
        except Exception:
            return {}

        class _App(EWrapper, EClient):
            def __init__(self) -> None:
                EClient.__init__(self, self)
                self.next_req_id = 1
                self.reqid_to_symbol: dict[int, str] = {}
                self.prices: dict[str, float] = {}
                self.done = threading.Event()
                self.error_flag = False

            def nextValidId(self, orderId: int) -> None:  # noqa: N802
                self.next_req_id = max(self.next_req_id, orderId)

            def error(self, reqId: int, errorCode: int, errorString: str, advancedOrderRejectJson: str = "") -> None:  # noqa: N803
                if errorCode in (502, 504):
                    self.error_flag = True
                    self.done.set()

            def tickPrice(self, reqId: int, tickType: int, price: float, attrib: Any) -> None:  # noqa: N803
                # 4 = LAST, 68 = DELAYED_LAST
                if price is None or price <= 0:
                    return
                if tickType not in (4, 68):
                    return
                symbol = self.reqid_to_symbol.get(reqId)
                if symbol:
                    self.prices[symbol] = float(price)

        if self.verbose:
            print(
                f"[IBKR] Worker client_id={client_id} connecting to {self.host}:{self.port}, "
                f"tickers={len(tickers)}"
            )
        app = _App()
        app.connect(self.host, self.port, client_id)
        t = threading.Thread(target=app.run, daemon=True)
        t.start()

        start = time.time()
        while app.next_req_id == 1 and time.time() - start < min(self.timeout, 3.0):
            time.sleep(0.05)

        req_base = max(app.next_req_id, 1000)
        unique = sorted({x.strip().upper() for x in tickers if x and x.strip()})
        for i, symbol in enumerate(unique):
            req_id = req_base + i
            app.reqid_to_symbol[req_id] = symbol
            c = Contract()
            c.symbol = symbol
            c.secType = "STK"
            c.exchange = "SMART"
            c.currency = "USD"
            app.reqMktData(req_id, c, "", True, False, [])

        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if app.error_flag:
                break
            if len(app.prices) >= len(unique):
                break
            time.sleep(0.05)

        for req_id in list(app.reqid_to_symbol.keys()):
            try:
                app.cancelMktData(req_id)
            except Exception:
                pass
        try:
            app.disconnect()
        except Exception:
            pass
        app.done.set()
        t.join(timeout=0.2)
        if self.verbose:
            print(
                f"[IBKR] Worker client_id={client_id} completed: "
                f"resolved={len(app.prices)}/{len(unique)}"
            )
        return app.prices

    def fetch_prices(self, tickers: list[str]) -> dict[str, float]:
        unique = sorted({x.strip().upper() for x in tickers if x and x.strip()})
        if not unique:
            return {}
        if self.verbose:
            print(
                f"[IBKR] Start price fetch: total_tickers={len(unique)}, workers={self.workers}, "
                f"batch_size={self.batch_size}"
            )

        if self.workers <= 1 or len(unique) <= self.batch_size:
            prices = self._fetch_prices_single_connection(unique, self.client_id)
            if self.verbose:
                print(f"[IBKR] Price fetch done: resolved={len(prices)}/{len(unique)}")
            return prices

        batches = [unique[i : i + self.batch_size] for i in range(0, len(unique), self.batch_size)]
        prices: dict[str, float] = {}
        max_workers = min(self.workers, len(batches))
        if self.verbose:
            print(f"[IBKR] Parallel batches={len(batches)}, max_workers={max_workers}")
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = []
            for idx, batch in enumerate(batches):
                worker_client_id = self.client_id + idx + 1
                futures.append(pool.submit(self._fetch_prices_single_connection, batch, worker_client_id))
            for fut in as_completed(futures):
                try:
                    result = fut.result()
                except Exception:
                    result = {}
                prices.update(result)
                if self.verbose:
                    print(f"[IBKR] Progress: resolved={len(prices)}/{len(unique)}")
        if self.verbose:
            print(f"[IBKR] Price fetch done: resolved={len(prices)}/{len(unique)}")
        return prices
