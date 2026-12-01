"""Submit the same v0.1 JSON to the ESA Flask route locally or over HTTP."""

from argparse import ArgumentParser
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PATH = "/api/v1/evaluate"


def load_json(directory, filename):
    return json.loads((directory / filename).read_text(encoding="utf-8"))


def post_http(url, body):
    request = Request(url.rstrip("/") + PATH, data=body, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except HTTPError as exc:
        with exc:
            return exc.code, exc.read()


def main(case_dir, esa_dir=None, esa_url=None):
    payload = dict(load_json(case_dir, "meta.json")["evaluation"],
                   truth=load_json(case_dir, "truth.json"), predictions=load_json(case_dir, "predictions.json"))
    body = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    (case_dir / "request.json").write_bytes(body)
    if not esa_url:
        sys.path.insert(0, str(esa_dir.resolve()))
        from app import create_app
        client = create_app().test_client()
    started = time.perf_counter()
    if esa_url:
        status, data = post_http(esa_url, body)
    else:
        response = client.post(PATH, data=body, content_type="application/json")
        status, data = response.status_code, response.data
    elapsed = time.perf_counter() - started
    if status != 200:
        raise SystemExit(f"{PATH} HTTP {status}: {data.decode('utf-8', errors='replace')}")
    result = json.loads(data)
    result["a1"] = {"evaluation_s": round(elapsed, 4)}
    (case_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"POST {PATH} HTTP {status}; mode={'http' if esa_url else 'flask-test-client'}; elapsed_s={elapsed:.4f}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case_directory", type=Path)
    parser.add_argument("--esa-dir", type=Path, default=Path.cwd())
    parser.add_argument("--esa-url")
    args = parser.parse_args()
    main(args.case_directory, args.esa_dir, args.esa_url)
