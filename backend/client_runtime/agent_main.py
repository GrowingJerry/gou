try:
    from .agent_runtime.cli import main
except ImportError:
    from agent_runtime.cli import main


if __name__ == '__main__':
    raise SystemExit(main())
