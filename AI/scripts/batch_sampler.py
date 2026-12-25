"""Ghép 30 batch mỗi epoch. Kiểm tra bằng python -m AI.scripts.batch_sampler."""

from collections import Counter, defaultdict

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix

from AI.scripts import build_dataset as b
from AI.scripts.reduce_afdb import AFDBSelector, load_data
from AI.scripts.split_dataset import records_for


def training_data(size=4500):
    """Trả về pool train đã rút gọn. Giữ riêng từng nguồn cho đến khi chọn xong."""
    x, rows = load_data("afdb", "train")
    chosen = AFDBSelector(x, rows).select(size)
    xm, rm = load_data("mitdb", "train")
    return np.concatenate([xm, x[chosen]]), rm + [rows[i] for i in chosen]


def afdb_schedule(rows, rng):
    """Mỗi cửa sổ AFDB dùng đúng một lần trong chu kỳ 30 hoặc 45 epoch."""
    by_record = defaultdict(lambda: defaultdict(list))
    for i, row in enumerate(rows):
        if row["dataset"] == "afdb":
            by_record[row["record"]][row["episode"]].append(i)
    length = sum(len(ids) for d in by_record.values() for ids in d.values())
    if length not in (4500, 6750):
        raise ValueError("Unexpected AFDB pool size")
    epochs = length // 150
    plan = [[] for _ in range(epochs)]
    offset = 0
    for episodes in by_record.values():
        # Chia vòng tròn theo cơn, nối tiếp vị trí giữa các record để đủ 150.
        local = [[] for _ in plan]
        for ids in episodes.values():
            for i in rng.permutation(ids):
                local[offset % epochs].append(int(i))
                offset += 1
        # Đổi chỗ trong cùng record để đưa cơn chưa thấy lên đầu chu kỳ.
        unseen = set(episodes)
        for t, bucket in enumerate(local):
            present = Counter(rows[i]["episode"] for i in bucket)
            for j, i in enumerate(bucket):
                key = rows[i]["episode"]
                if key in unseen and present[key] == 1:
                    continue
                if not unseen.difference(present):
                    break
                for later in local[t + 1:]:
                    if sum(rows[k]["episode"] == key for k in later) >= 16:
                        continue
                    swap = next((p for p, k in enumerate(later)
                                 if rows[k]["episode"] in unseen and not present[rows[k]["episode"]]), None)
                    if swap is not None:
                        bucket[j], later[swap] = later[swap], i
                        present[key] -= 1
                        present[rows[bucket[j]]["episode"]] += 1
                        break
            unseen.difference_update(rows[i]["episode"] for i in bucket)
            plan[t].extend(bucket)
    for ids in plan:
        if (len(ids) != 150 or max(Counter(rows[i]["record"] for i in ids).values()) > 32
                or max(Counter(rows[i]["episode"] for i in ids).values()) > 16):
            raise RuntimeError("Invalid AFDB schedule")
    return plan


class BatchSampler:
    """Lấy chỉ số để X, y và nhãn nguồn luôn đi cùng nhau khi shuffle."""

    def __init__(self, rows, seed=42):
        self.rows = rows
        self.rng = np.random.default_rng(seed)
        self.freq = np.zeros(len(rows), dtype=int)
        self.epoch = 0
        self.afdb = afdb_schedule(rows, self.rng)
        self.pools = defaultdict(list)
        for i, row in enumerate(rows):
            if row["part"] != "train" or row["record"] not in records_for(row["dataset"], "train"):
                raise ValueError("Only training records can enter the sampler")
            if row["dataset"] == "afdb":
                continue
            tags = row["beats"]
            if row["label"] == b.NORMAL:
                key = "normal"
            elif row["label"] == b.AFIB:
                key = "af"
            elif tags == {"V"}:
                key = "v"
            elif "V" in tags:
                key = "mix"
            else:
                key = "209" if row["record"] == "209" else "other"
            self.pools[key].append(i)
        self.af = np.asarray(self.pools["af"])
        self.has_beats = np.array([bool(rows[i]["beats"]) for i in self.af])
        # Tối ưu nhị phân tránh tình trạng chọn tham lam hết chỗ ở các cơn hiếm.
        matrix = [self.has_beats, ~self.has_beats]
        lower, upper = [84, 66], [84, 66]
        for key, limit in (("patient", 50), ("episode", 15)):
            groups = defaultdict(list)
            for j, i in enumerate(self.af):
                groups[rows[i][key]].append(j)
            for positions in groups.values():
                mask = np.zeros(len(self.af), dtype=bool)
                mask[positions] = True
                matrix.append(mask)
                lower.append(0)
                upper.append(limit)
        self.constraints = LinearConstraint(csc_matrix(np.array(matrix, float)), lower, upper)

    def _afib_mitdb(self):
        cost = self.freq[self.af] + self.rng.random(len(self.af)) * .001
        solution = milp(cost, integrality=1, bounds=Bounds(0, 1), constraints=self.constraints)
        if not solution.success:
            raise RuntimeError(f"AFib quotas infeasible: {solution.message}")
        take = solution.x > .5
        return self.af[take & self.has_beats], self.af[take & ~self.has_beats]

    def _least_used(self, key, n):
        ids = self.rng.permutation(self.pools[key])
        if len(ids) < n:
            raise ValueError(f"{key} has only {len(ids)} eligible windows")
        return ids[np.argsort(self.freq[ids], kind="stable")[:n]]

    def next_epoch(self):
        if self.epoch and self.epoch % len(self.afdb) == 0:
            self.afdb = afdb_schedule(self.rows, self.rng)
        with_beats, without = self._afib_mitdb()
        groups = [
            self._least_used("normal", 300), with_beats, without,
            self.afdb[self.epoch % len(self.afdb)], self._least_used("v", 190),
            self._least_used("mix", 20),
            np.r_[self._least_used("209", 27), self._least_used("other", 63)],
        ]
        pools = [list(self.rng.permutation(g)) for g in groups]
        # 24*3 + 6*2 = 84 AFib có ngoại tâm thu. 20 batch có 1 Premature hỗn hợp.
        af_counts = self.rng.permutation([3]*24 + [2]*6)
        mixed = self.rng.permutation([1]*20 + [0]*10)
        batches = []
        for a, m in zip(af_counts, mixed):
            quota = (10, a, 5-a, 5, 7-m, m, 3)
            ids = [pool.pop() for pool, n in zip(pools, quota) for _ in range(n)]
            batches.append(self.rng.permutation(ids))
        batches = np.asarray(batches)
        if np.unique(batches).size != 900 or any(pools):
            raise RuntimeError("Repeated or unused window in epoch")
        self.freq[batches.ravel()] += 1
        self.epoch += 1
        return batches


def audit(rows, seed=42):
    sampler = BatchSampler(rows, seed)
    seen = set()
    y = np.array([r["label"] for r in rows])
    domain = np.array([r["domain"] for r in rows])
    for epoch in range(len(sampler.afdb)):
        ids = sampler.next_epoch()
        if not all(np.all((y[ids] == label).sum(1) == 10) for label in range(3)):
            raise RuntimeError("Class balance failed")
        if not np.all(domain[ids].sum(1) == 5) or np.any((domain[ids] == 1) & (y[ids] != b.AFIB)):
            raise RuntimeError("AFib domain balance failed")
        mit = [rows[i] for i in ids.ravel() if y[i] == b.AFIB and domain[i] == 0]
        if (max(Counter(r["episode"] for r in mit).values()) > 15
                or max(Counter(r["patient"] for r in mit).values()) > 50
                or sum(bool(r["beats"]) for r in mit) != 84):
            raise RuntimeError("MITDB AFib limits failed")
        seen.update(rows[i]["episode"] for i in ids.ravel() if domain[i])
        if epoch + 1 in (1, 3, 5, 10, 15, 30, 45):
            print(f"Seed {seed}, epoch {epoch+1}: {len(seen)} AFDB episodes seen")
    if not np.all(sampler.freq[domain == 1] == 1):
        raise RuntimeError("AFDB cycle incomplete")
    print(f"Checked {sampler.epoch*30} batches. Max reuse: {sampler.freq.max()}")


if __name__ == "__main__":
    _, metadata = training_data()
    audit(metadata)
