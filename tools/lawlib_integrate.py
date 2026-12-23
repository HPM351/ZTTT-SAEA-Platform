"""旧命令兼容入口，统一从已复核的内置条目更新，不再覆盖用户编辑。"""
import sys

if __package__:
    from .lawlib_seed import DB, init
else:
    from lawlib_seed import DB, init


def main(dry=False):
    return init(DB, dry=dry)


if __name__ == "__main__":
    main(dry="--dry" in sys.argv)
