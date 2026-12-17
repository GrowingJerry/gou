try:
    from .agent_runtime.cli import main
except ImportError:
    from agent_runtime.cli import main


raise SystemExit(main())
