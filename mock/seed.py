"""播种 mock 店铺数据：30 个订单，覆盖 5 类售后状态与关键边界。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.backend.local import seed  # noqa: E402


def main() -> None:
    n = seed()
    print("已播种 %d 个订单" % n)


if __name__ == "__main__":
    main()
