"""Load simulator (requirement G2): moving riders + many orders, over real HTTP.

    python scripts/simulate.py                                  # 200 orders, 100 riders
    python scripts/simulate.py --orders 300 --seconds 120
    python scripts/simulate.py --url https://your-app.example.com

It plays every role: customers order, the payment provider pays, restaurants cook,
riders ping, accept and deliver. It keeps its own notes about who carries what, so it
can catch the server breaking a rule instead of trusting the server's word.
The server needs EVAL_HOOKS_ENABLED=true.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import random
import ssl
import sys
import time
import uuid
from datetime import datetime

import httpx

NEAR = {"lat": 12.9716, "lng": 77.5946}
PING_EVERY_SECONDS = 5
TRACK_EVERY = 5                   # one in five customers watches the order live
IGNORE_OFFER_CHANCE = 0.05        # some riders never answer, so timeouts get tested too


class Simulation:
    def __init__(self, args):
        self.args = args
        # Every user gets their own HTTP client, like a real phone. One shared client with
        # hundreds of connections became so slow that it, not the server, was the limit.
        self.ssl_context = ssl.create_default_context()
        self.clients = {}          # token -> HTTP client
        self.secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
        self.ready_time = {}       # order_id -> when it became READY
        self.first_offer = {}      # order_id -> when a rider first saw an offer
        self.server_ready = {}     # order_id -> READY time by the server's clock
        self.server_offer = {}     # order_id -> first offer time by the server's clock
        self.assigned_to = {}      # order_id -> rider_id
        self.delivered = set()
        self.carrying = {}         # rider_id -> number of orders right now
        self.ignored = 0
        self.rejected = 0
        self.problems = []
        self.finished = False
        self.deliveries = []       # running delivery tasks
        self.trackers = []         # running live tracking streams
        self.location_events = 0
        self.streams_completed = 0
        self.event_delays = []     # seconds between a rider's ping and the customer seeing it

    def client_for(self, token):
        if token not in self.clients:
            self.clients[token] = httpx.AsyncClient(
                base_url=self.args.url, timeout=30, verify=self.ssl_context
            )
        return self.clients[token]

    async def close(self):
        for client in self.clients.values():
            await client.aclose()

    async def post(self, path, token, body=None, headers=None):
        all_headers = {"Authorization": "Bearer " + token}
        if headers is not None:
            all_headers.update(headers)
        return await self.client_for(token).post(path, json=body, headers=all_headers)

    def expect_ok(self, response, what):
        if response.status_code not in (200, 201):
            self.problems.append(what + ": HTTP " + str(response.status_code) + " " + response.text[:200])
            return False
        return True

    async def run_order(self, delay, customer, restaurant, track):
        """Customer orders, provider pays, restaurant accepts and cooks."""
        await asyncio.sleep(delay)
        body = {"restaurant_id": restaurant["id"], "items": [{"name": "Thali", "quantity": 1, "price": 180}]}
        key = {"Idempotency-Key": str(uuid.uuid4())}
        # Send the same request twice, like a phone on a bad network.
        first = await self.post("/api/orders", customer["token"], body, key)
        second = await self.post("/api/orders", customer["token"], body, key)
        if not self.expect_ok(first, "create order") or not self.expect_ok(second, "repeat order"):
            return
        order = first.json()
        if second.json()["id"] != order["id"]:
            self.problems.append("same Idempotency-Key created two orders")
        if track:
            self.trackers.append(asyncio.create_task(self.track(customer, order["id"])))

        event = {
            "id": "evt_" + uuid.uuid4().hex,
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": order["total"]},
        }
        raw = json.dumps(event).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = hmac.new(self.secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        response = await self.client_for("payment provider").post(
            "/api/payments/webhook",
            content=raw,
            headers={"X-Signature": "t=" + timestamp + ",v1=" + signature, "Content-Type": "application/json"},
        )
        self.expect_ok(response, "payment webhook")

        for status in ("ACCEPTED", "READY"):
            if status == "READY":
                self.ready_time[order["id"]] = time.time()
            response = await self.post(
                "/api/orders/" + order["id"] + "/status", restaurant["token"], {"status": status}
            )
            if self.expect_ok(response, "restaurant sets " + status) and status == "READY":
                self.server_ready[order["id"]] = datetime.fromisoformat(response.json()["timestamps"]["ready_at"])

    async def track(self, customer, order_id):
        """Watch one order over SSE until the server closes the stream."""
        steps = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"]
        last_status = "PLACED"
        headers = {"Authorization": "Bearer " + customer["token"]}
        async with self.client_for(customer["token"]).stream("GET", "/api/orders/" + order_id + "/track", headers=headers) as response:
            if response.status_code != 200:
                self.problems.append("track: HTTP " + str(response.status_code))
                return
            event_name = ""
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    event_name = line[7:]
                if not line.startswith("data: "):
                    continue
                data = json.loads(line[6:])
                if steps.index(data["status"]) < steps.index(last_status):
                    self.problems.append("tracking went backwards for order " + order_id)
                last_status = data["status"]
                if data["eta_seconds"] is None or data["eta_seconds"] < 0:
                    self.problems.append("bad ETA for order " + order_id)
                if event_name == "location":
                    self.location_events += 1
                    self.event_delays.append(time.time() - data["rider_location"]["updated_at"])
        if last_status == "DELIVERED":
            self.streams_completed += 1
        else:
            self.problems.append("tracking ended at " + last_status + " for order " + order_id)

    async def ping_loop(self, rider):
        lat = NEAR["lat"] + random.uniform(-0.025, 0.025)
        lng = NEAR["lng"] + random.uniform(-0.025, 0.025)
        await asyncio.sleep(random.uniform(0, PING_EVERY_SECONDS))
        while not self.finished:
            lat = lat + random.uniform(-0.0005, 0.0005)
            lng = lng + random.uniform(-0.0005, 0.0005)
            response = await self.post(
                "/api/riders/" + rider["id"] + "/location", rider["token"], {"lat": lat, "lng": lng}
            )
            self.expect_ok(response, "ping")
            await asyncio.sleep(PING_EVERY_SECONDS)

    async def offer_loop(self, rider):
        base = "/api/riders/" + rider["id"] + "/offers"
        ignored_ids = set()
        while not self.finished:
            response = await self.client_for(rider["token"]).get(base, headers={"Authorization": "Bearer " + rider["token"]})
            if self.expect_ok(response, "list offers"):
                for offer in response.json()["offers"]:
                    if offer["offer_id"] in ignored_ids:
                        continue
                    if offer["order_id"] not in self.ready_time:
                        continue           # left over from an earlier run, not ours
                    if offer["order_id"] not in self.first_offer:
                        self.first_offer[offer["order_id"]] = time.time()
                        self.server_offer[offer["order_id"]] = datetime.fromisoformat(offer["offered_at"])
                    if random.random() < IGNORE_OFFER_CHANCE:
                        ignored_ids.add(offer["offer_id"])
                        self.ignored += 1
                        continue
                    await self.accept(rider, offer, base)
            await asyncio.sleep(1)

    async def accept(self, rider, offer, base):
        # Two identical accepts in parallel: the server must count them once.
        url = base + "/" + offer["offer_id"] + "/accept"
        answers = await asyncio.gather(self.post(url, rider["token"]), self.post(url, rider["token"]))
        won = False
        for answer in answers:
            if answer.status_code == 200:
                won = True
            elif answer.status_code == 409:
                self.rejected += 1
            else:
                self.expect_ok(answer, "accept")
        if not won:
            return

        order_id = offer["order_id"]
        if order_id in self.assigned_to:
            self.problems.append("DOUBLE ASSIGNMENT of order " + order_id)
            return
        self.assigned_to[order_id] = rider["id"]
        self.carrying[rider["id"]] = self.carrying.get(rider["id"], 0) + 1
        if self.carrying[rider["id"]] > rider["capacity"]:
            self.problems.append("rider " + rider["id"] + " is over capacity")
        self.deliveries.append(asyncio.create_task(self.deliver(rider, order_id)))

    async def deliver(self, rider, order_id):
        url = "/api/orders/" + order_id + "/status"
        await asyncio.sleep(random.uniform(1, 5))
        response = await self.post(url, rider["token"], {"status": "PICKED_UP"})
        self.expect_ok(response, "pick up")
        await asyncio.sleep(random.uniform(5, 20))
        # Lower our own count first: the server frees the slot while handling this request.
        self.carrying[rider["id"]] -= 1
        response = await self.post(url, rider["token"], {"status": "DELIVERED"})
        if self.expect_ok(response, "deliver"):
            self.delivered.add(order_id)

    async def run(self):
        args = self.args
        response = await self.client_for("setup").post("/api/eval/actors", json={
            "riders": args.riders, "restaurants": 10, "customers": 50,
            "near": NEAR, "rider_capacity": 2,
        })
        response.raise_for_status()
        actors = response.json()

        loops = []
        for rider in actors["riders"]:
            loops.append(asyncio.create_task(self.ping_loop(rider)))
            loops.append(asyncio.create_task(self.offer_loop(rider)))
        orders = []
        for i in range(args.orders):
            delay = args.seconds * i / args.orders
            orders.append(self.run_order(delay, random.choice(actors["customers"]),
                                         random.choice(actors["restaurants"]), i % TRACK_EVERY == 0))
        started = time.time()
        await asyncio.gather(*orders)
        print("All orders placed after %.0f s. Waiting for deliveries..." % (time.time() - started), flush=True)

        deadline = time.time() + 150
        while len(self.delivered) < args.orders and time.time() < deadline:
            await asyncio.sleep(1)
        self.finished = True
        await asyncio.gather(*loops)
        await asyncio.gather(*self.deliveries)
        # Streams close by themselves after DELIVERED; any still open is a problem.
        if len(self.trackers) > 0:
            still_open = (await asyncio.wait(self.trackers, timeout=5))[1]
            for task in still_open:
                task.cancel()
                self.problems.append("a tracking stream did not close")
        return self.report()

    def print_waits(self, label, waits):
        if len(waits) == 0:
            return
        waits.sort()
        print("%-24s median %.2f s, 95%% %.2f s, worst %.2f s"
              % (label, waits[len(waits) // 2], waits[int(len(waits) * 0.95)], waits[-1]))

    def report(self):
        dispatch_waits = []        # the server's own speed, without the network
        seen_waits = []            # what the rider notices: + network + polling once a second
        for order_id in self.first_offer:
            seen_waits.append(self.first_offer[order_id] - self.ready_time[order_id])
            if order_id in self.server_ready:
                wait = self.server_offer[order_id] - self.server_ready[order_id]
                dispatch_waits.append(wait.total_seconds())
        print("Orders delivered:        %d / %d" % (len(self.delivered), self.args.orders))
        print("Offers ignored by rider: %d (these had to time out)" % self.ignored)
        print("Late accepts rejected:   %d" % self.rejected)
        self.print_waits("READY -> offer created:", dispatch_waits)
        self.print_waits("READY -> offer seen:", seen_waits)
        if len(self.event_delays) > 0:
            self.event_delays.sort()
            print("Live tracking:           %d streams, %d location events, median delay %.0f ms"
                  % (self.streams_completed, self.location_events,
                     self.event_delays[len(self.event_delays) // 2] * 1000))
        if len(self.delivered) < self.args.orders:
            self.problems.append("not every order was delivered")
        print("Problems:                %d" % len(self.problems))
        for problem in self.problems[:20]:
            print("  - " + problem)
        return len(self.problems) == 0


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--seconds", type=float, default=60, help="spread the orders over this long")
    args = parser.parse_args()
    simulation = Simulation(args)
    try:
        ok = await simulation.run()
    finally:
        await simulation.close()
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
