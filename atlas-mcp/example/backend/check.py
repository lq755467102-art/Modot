"""Read-only status check for the example."""

from backend.status import read_status


def check_status():
    return {"status": read_status()}


if __name__ == "__main__":
    print(check_status())
