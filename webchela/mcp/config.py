import argparse
import os


DEFAULTS = {
    "grpc_target": "localhost:50051",
    "transport": "stdio",
    "http_host": "127.0.0.1",
    "http_port": 8080,
    "http_token": None,
    "max_concurrent": 2,
    "queue_timeout": 30.0,
    "task_timeout": 300.0,
    "max_body_chars": 20000,
}

ENV_KEYS = {
    "grpc_target": "WEBCHELA_GRPC_TARGET",
    "transport": "WEBCHELA_MCP_TRANSPORT",
    "http_host": "WEBCHELA_MCP_HTTP_HOST",
    "http_port": "WEBCHELA_MCP_HTTP_PORT",
    "http_token": "WEBCHELA_MCP_HTTP_TOKEN",
    "max_concurrent": "WEBCHELA_MCP_MAX_CONCURRENT",
    "queue_timeout": "WEBCHELA_MCP_QUEUE_TIMEOUT",
    "task_timeout": "WEBCHELA_MCP_TASK_TIMEOUT",
    "max_body_chars": "WEBCHELA_MCP_MAX_BODY_CHARS",
}


class ConfigError(Exception):
    pass


class Config:
    def __init__(self, env=None, args=None):
        env = os.environ if env is None else env
        values = dict(DEFAULTS)

        for key, env_key in ENV_KEYS.items():
            raw = env.get(env_key)
            if raw:
                values[key] = self._cast(key, raw, env_key)

        if args:
            for key in ENV_KEYS:
                arg_value = getattr(args, key, None)
                if arg_value is not None:
                    values[key] = arg_value

        if values["transport"] not in ("stdio", "http"):
            raise ConfigError("Unsupported transport: {} (stdio or http expected)".format(values["transport"]))

        if values["transport"] == "http" and not values["http_token"]:
            raise ConfigError("WEBCHELA_MCP_HTTP_TOKEN is required for http transport")

        if values["max_concurrent"] < 1:
            raise ConfigError("{} must be >= 1".format(ENV_KEYS["max_concurrent"]))

        self.grpc_target = values["grpc_target"]
        self.transport = values["transport"]
        self.http_host = values["http_host"]
        self.http_port = values["http_port"]
        self.http_token = values["http_token"]
        self.max_concurrent = values["max_concurrent"]
        self.queue_timeout = values["queue_timeout"]
        self.task_timeout = values["task_timeout"]
        self.max_body_chars = values["max_body_chars"]

    @staticmethod
    def _cast(key, raw, env_key):
        try:
            if key in ("http_port", "max_concurrent", "max_body_chars"):
                return int(raw)
            if key in ("queue_timeout", "task_timeout"):
                return float(raw)
            return raw
        except ValueError:
            raise ConfigError("Invalid value for {}: {!r}".format(env_key, raw))


def build_parser():
    parser = argparse.ArgumentParser(
        prog="webchela.mcp",
        description="MCP server for webchela browser automation daemon")
    parser.add_argument("--grpc-target", dest="grpc_target",
                        help="gRPC target of webchela daemon (default: {})".format(DEFAULTS["grpc_target"]))
    parser.add_argument("--transport", choices=["stdio", "http"],
                        help="MCP transport (default: stdio)")
    parser.add_argument("--http-host", dest="http_host",
                        help="Bind address for http transport (default: {})".format(DEFAULTS["http_host"]))
    parser.add_argument("--http-port", dest="http_port", type=int,
                        help="Port for http transport (default: {})".format(DEFAULTS["http_port"]))
    parser.add_argument("--http-token", dest="http_token",
                        help="Bearer token for http transport")
    parser.add_argument("--max-concurrent", dest="max_concurrent", type=int,
                        help="Max concurrent webchela tasks (default: {})".format(DEFAULTS["max_concurrent"]))
    parser.add_argument("--queue-timeout", dest="queue_timeout", type=float,
                        help="Seconds to wait for a concurrency slot (default: {})".format(DEFAULTS["queue_timeout"]))
    parser.add_argument("--task-timeout", dest="task_timeout", type=float,
                        help="Seconds for a whole webchela task (default: {})".format(DEFAULTS["task_timeout"]))
    parser.add_argument("--max-body-chars", dest="max_body_chars", type=int,
                        help="Max page body characters returned to agent (default: {})".format(DEFAULTS["max_body_chars"]))
    return parser
