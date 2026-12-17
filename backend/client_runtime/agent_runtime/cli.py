import argparse
import asyncio
import logging
import signal

from .config import AgentConfig
from .registration import BindingRequired, RegistrationRejected
from .runtime import AgentRuntime


logger = logging.getLogger(__name__)


def build_parser():
    parser = argparse.ArgumentParser(description='UI Test Platform Agent')
    parser.add_argument('--mode', choices=('agent',), required=True)
    parser.add_argument('--server', required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--bind', default=None, help='平台生成的一次性绑定码')
    return parser


async def run_agent(config, **dependencies):
    runtime = AgentRuntime(config, **dependencies)
    loop = asyncio.get_running_loop()
    previous_handlers = {}

    def handle_signal(signum, _frame):
        logger.info('收到退出信号，正在清理 Agent')
        loop.call_soon_threadsafe(runtime.stop)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, handle_signal)
    except ValueError:
        previous_handlers.clear()
    try:
        await runtime.run()
    finally:
        for signum, previous in previous_handlers.items():
            signal.signal(signum, previous)


def main(argv=None):
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )
    config = AgentConfig(server=args.server, name=args.name, bind_code=args.bind)
    try:
        asyncio.run(run_agent(config))
    except KeyboardInterrupt:
        return 0
    except BindingRequired as exc:
        logger.error('Agent 绑定失败: %s', exc)
        return 1
    except RegistrationRejected as exc:
        logger.error('Agent 注册被拒绝: %s', exc)
        return 1
    return 0
