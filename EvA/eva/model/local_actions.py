"""OpenAI-compatible local chat transport for typed actions. No shell or agent runtime."""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import socket
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit


class InferenceUnavailable(Exception):
    pass


class InvalidModelReply(Exception):
    pass


class LocalActionModel:
    provider = "local-inference"

    def __init__(self):
        self.model = os.getenv("EVA_LOCAL_LLM_MODEL", "")
        self.revision = os.getenv("EVA_LOCAL_LLM_REVISION") or None
        self.base_url = os.getenv("EVA_LOCAL_LLM_BASE_URL", "http://127.0.0.1:18434/v1")
        self.timeout = max(1, min(120, float(os.getenv("EVA_LOCAL_LLM_TIMEOUT_S", 30))))
        self.slots = threading.BoundedSemaphore(
            max(1, min(4, int(os.getenv("EVA_LOCAL_LLM_CONCURRENCY", 1))))
        )

    def _connection(self, timeout):
        parts = urlsplit(self.base_url)
        host = parts.hostname
        if (
            not host
            or parts.scheme not in ("http", "https")
            or parts.username
            or parts.query
            or parts.fragment
        ):
            raise InferenceUnavailable("configure a local OpenAI-compatible endpoint")
        if host != "localhost":
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                raise InferenceUnavailable(
                    "use localhost or the inference server's local IP address"
                ) from None
            if not (
                ip.is_private
                and not ip.is_unspecified
                and not ip.is_multicast
                and not ip.is_link_local
            ):
                raise InferenceUnavailable("configure a local inference address")
        cls = (
            http.client.HTTPSConnection
            if parts.scheme == "https"
            else http.client.HTTPConnection
        )
        return cls(host, parts.port, timeout=timeout), parts.path.rstrip(
            "/"
        ) + "/chat/completions"

    def action(self, messages, deadline):
        if not self.model:
            raise InferenceUnavailable("set EVA_LOCAL_LLM_MODEL on the gateway")
        start = time.monotonic()
        if not self.slots.acquire(timeout=max(0, deadline - start)):
            raise InferenceUnavailable("local inference queue timed out")
        admitted = time.monotonic()
        stop = min(deadline, admitted + self.timeout)
        conn = None
        timer = None
        try:
            if stop <= admitted:
                raise InferenceUnavailable("turn deadline reached")
            conn, path = self._connection(stop - admitted)
            key_file = os.getenv("EVA_LOCAL_LLM_API_KEY_FILE")
            key = (
                Path(key_file).read_text().strip()
                if key_file
                else os.getenv("EVA_LOCAL_LLM_API_KEY")
            )
            request_id = uuid.uuid4().hex
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-Request-Id": request_id,
            }
            if key:
                headers["Authorization"] = "Bearer " + key
            body = {
                "model": self.model,
                "messages": messages,
                "temperature": 0,
                "stream": True,
                "max_tokens": 512,
            }
            conn.connect()
            sock = conn.sock

            def interrupt():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(max(0, stop - time.monotonic()), interrupt)
            timer.daemon = True
            timer.start()
            conn.request("POST", path, body=json.dumps(body).encode(), headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raise InferenceUnavailable(
                    f"local inference returned HTTP {response.status}"
                )
            info = {
                "model": self.model,
                "revision": self.revision,
                "client_request_id": request_id,
                "request_id": response.getheader("x-request-id"),
                "queue_ms": round((admitted - start) * 1000, 2),
                "first_token_ms": None,
            }
            if "text/event-stream" in (response.getheader("Content-Type") or ""):
                chunks, size = [], 0
                while time.monotonic() < stop:
                    line = response.readline(32769)
                    size += len(line)
                    if len(line) > 32768 or size > 262144:
                        raise InvalidModelReply(
                            "model response exceeds the byte budget"
                        )
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        break
                    packet = json.loads(data)
                    if packet.get("id"):
                        info["request_id"] = packet["id"]
                    if packet.get("model"):
                        info["model"] = packet["model"]
                    choices = packet.get("choices") or []
                    delta = choices[0].get("delta", {}) if choices else {}
                    if (
                        delta.get("content") or delta.get("reasoning_content")
                    ) and info["first_token_ms"] is None:
                        info["first_token_ms"] = round(
                            (time.monotonic() - admitted) * 1000, 2
                        )
                    chunks.append(delta.get("content") or "")
                content = "".join(chunks)
            else:
                raw = response.read(32769)
                if len(raw) > 32768:
                    raise InvalidModelReply("model response exceeds the byte budget")
                packet = json.loads(raw)
                info.update(
                    request_id=packet.get("id", info["request_id"]),
                    model=packet.get("model", self.model),
                )
                content = packet["choices"][0]["message"]["content"]
            if time.monotonic() >= stop:
                raise InferenceUnavailable("local inference deadline reached")
            if not isinstance(content, str) or len(content) > 8192:
                raise InvalidModelReply("invalid action payload")
            content = content.strip()
            if content.startswith("```json") and content.endswith("```"):
                content = content[7:-3]
            action = json.loads(content)
            if not isinstance(action, dict):
                raise InvalidModelReply("a single JSON action is required")
            info["completion_ms"] = round((time.monotonic() - admitted) * 1000, 2)
            return action, info
        except (OSError, http.client.HTTPException):
            raise InferenceUnavailable(
                "local inference endpoint is unreachable"
            ) from None
        except (
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            UnicodeError,
            RecursionError,
        ):
            raise InvalidModelReply(
                "local inference returned an invalid JSON action"
            ) from None
        finally:
            if timer:
                timer.cancel()
            if conn:
                conn.close()
            self.slots.release()
