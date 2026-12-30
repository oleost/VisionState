"""Teacher targets for distillation (`docs/WHEEL_READER_PLAN.md` §4.2, step 4).

python distill.py <tag> <model> <set> [<set> ...]

<model> is an ensemble as bench.Model takes it ("a.pt+b.pt+..."). For every training set, writes
data/<set>_t_<tag>.npz {"T": N x BINS float16, "mid": the labels of the cells they were made for}:
the ensemble's probabilities, the mean log probability of all its parts that can read the set
(one-cell parts on a set without a _ctx twin, such as synth). A _ctx set uses its one-cell twin's targets, so name the one-cell sets only; cell i
of both must be the same wheel (checked by their labels: ``twins``).
train.py --teacher <tag> then trains towards them.
"""

import argparse

import numpy as np

import bench
from train import HERE, load, predict


def twins(name: str, cells: dict, context: dict) -> None:
    """Stops unless the two sets hold the same wheels in the same order: the teacher's answers on
    both are averaged cell by cell (drawn rows once were two sets of unrelated wheels, issue #103)."""
    for key in ("mid", "half", "img", "rot"):
        if key not in cells and key not in context:
            continue
        if key not in cells or key not in context or not np.array_equal(cells[key], context[key]):
            raise SystemExit(f"{name} and {name}_ctx are not the same cells ({key} differs): build both again")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tag")
    ap.add_argument("model")
    ap.add_argument("sets", nargs="+")
    a = ap.parse_args()
    parts = bench.Model(a.model).parts
    for name in a.sets:
        data = load(name)
        cells, context = data["X"], None
        if (HERE / "data" / f"{name}_ctx.npz").exists():
            twin = load(f"{name}_ctx")
            twins(name, data, twin)
            context = twin["X"]
        use = [m for m in parts if context is not None or not bench._is_ctx(m)]
        logp = sum(predict(m, context if bench._is_ctx(m) else cells) for m in use) / len(use)
        target = bench.softmax(logp.astype(np.float64)).astype(np.float16)
        np.savez(HERE / "data" / f"{name}_t_{a.tag}.npz", T=target, mid=data["mid"])
        print(name, len(cells), "from", len(use), "parts", flush=True)


if __name__ == "__main__":
    main()
