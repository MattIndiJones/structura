"""Start an interactive worker through a private, already inherited pipe."""
import sys
from multiprocessing.connection import PipeConnection


if __name__ == "__main__":
    with PipeConnection(int(sys.argv[1])) as channel:
        entry, target, modules = channel.recv()
        entry(channel, target, modules)
