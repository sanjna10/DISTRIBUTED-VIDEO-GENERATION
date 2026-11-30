import argparse

from .pipeline import make_video


def main() -> None:
    parser = argparse.ArgumentParser(prog="mathvid", description="Generate a math explainer video")
    parser.add_argument("prompt", help='e.g. "Why does the Pythagorean theorem hold?"')
    args = parser.parse_args()
    make_video(args.prompt)


if __name__ == "__main__":
    main()
