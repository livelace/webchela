from webchela.mcp.config import Config, build_parser
from webchela.mcp.server import run


def main():
    parser = build_parser()
    args = parser.parse_args()

    config = Config(args=args)
    run(config)


if __name__ == "__main__":
    main()
