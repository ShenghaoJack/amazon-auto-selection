"""离线复算，不访问付费接口。"""
import argparse
import json

from . import run_analysis


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="扩搜属性标准化交付文件")
    parser.add_argument("--market", required=True, help="站点，如 US")
    parser.add_argument("--keepa", help="月均排名缓存 JSON")
    parser.add_argument("--out", required=True, help="输出目录")
    args = parser.parse_args()
    result = run_analysis(args.source, args.out, market=args.market, cache=args.keepa)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
