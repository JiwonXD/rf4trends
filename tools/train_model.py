# train_model.py — RandomForest를 학습해 rf4site/model_data.json으로 export (D-43)
#
# 운영(scoring.py)이 쓰는 모델 자체는 이 파일이 만드는 게 전부다 — 태블릿엔
# sklearn이 깔리지 않으므로(TUR에 패키지 없음, pip 소스빌드는 비현실적), 학습은
# PC(tools/mlenv)에서만 하고 결과(트리 구조 + 인코딩 표)를 순수 데이터로 내보낸다.
# 런타임(rf4site/model.py)은 이 JSON만 읽고 numpy/sklearn 없이 추론한다.
#
# 실행: tools/mlenv/Scripts/python.exe tools/train_model.py "C:\\경로\\rf4.db" [--force]
#   DB만 새 것으로 바꿔 같은 명령을 다시 돌리면 된다(D-98). 덮어쓰기 전에 지금 모델과
#   새 모델을 "지금 모델 학습 이후에 쌓인 제보"로 비교하고, 새 모델이 더 낮으면
#   model_data.json을 그대로 둔다(--force면 그래도 씀). 되돌리기는 git checkout.

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from sklearn.ensemble import RandomForestClassifier
from sklearn.preprocessing import OrdinalEncoder
from sklearn.impute import SimpleImputer
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.metrics import accuracy_score
import numpy as np
import pandas as pd

# 순서형 클래스 인덱스: 0=비활성 1=탐색(구 불명) 2=활성 3=강한 활성.
# 모델 산출물엔 라벨 텍스트를 담지 않는다 — 인덱스↔표시문구 매핑은 scoring.py가 소유.
LABEL_TO_IDX = {"비활성": 0, "불명": 1, "탐색": 1, "활성": 2, "강한 활성": 3}

NUMERIC = ["n_rare", "n_trophy", "n_normal", "n_total", "consistency", "family_consistency",
           "trophy_ratio_max", "trophy_ratio_min", "trophy_ratio_avg",
           "rare_ratio_max", "rare_ratio_min", "rare_ratio_avg",
           "hours_since_reset"]
CATEGORICAL = ["species", "window", "top_waterbody"]
FEATURE_ORDER = NUMERIC + CATEGORICAL
SEED = 42

# 494건 기준 120조합 그리드서치 + 5-시드 재검증 결과 (단일 시드 1등은 선택 과적합이라 배제,
# 다중시드 평균 1위 채택). 기존 depth6/leaf5/gini/sqrt 대비 +3%p대는 depth 완화가 기여.
N_ESTIMATORS = 200   # 400/800도 차이 없음 확인
MAX_DEPTH = 12
MIN_SAMPLES_LEAF = 5
MAX_FEATURES = 0.3
CRITERION = "entropy"

# 관리자 제보 가중치(D-98) — 관리자 라벨을 일반 유저 라벨의 몇 배로 볼지.
# source가 NULL인 옛 라벨은 라벨이 관리자 전용이던 시절(D-24~D-33 이전)분이라 관리자로 친다.
ADMIN_WEIGHT = 5

OUT_PATH = Path(__file__).parent.parent / "rf4site" / "model_data.json"


def load(db_path):
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT * FROM labels").fetchall()
    cols = [d[0] for d in conn.execute("SELECT * FROM labels LIMIT 1").description]
    conn.close()
    df = pd.DataFrame(rows, columns=cols)
    df = df[df["window"] != "3d"]
    df = df[df["label"].isin(LABEL_TO_IDX)].copy()
    df["y"] = df["label"].map(LABEL_TO_IDX).astype(int)
    return df


def export_tree(tree):
    """단일 sklearn DecisionTree(tree_)를 순수 파이썬 추론용 배열로 변환.
    leaf의 value는 정규화된 클래스 확률(합 1)로 미리 변환해둔다 — 추론 시 나눗셈 불필요."""
    t = tree.tree_
    values = []
    for v in t.value:  # shape (n_nodes, 1, n_classes), 클래스별 가중 표본 수
        counts = v[0]
        total = counts.sum()
        values.append((counts / total).tolist() if total > 0 else [0.25] * 4)
    return {
        "children_left": t.children_left.tolist(),
        "children_right": t.children_right.tolist(),
        "feature": t.feature.tolist(),   # -2면 리프
        "threshold": t.threshold.tolist(),
        "value": values,
    }


def old_model_preds(df):
    """덮어쓰기 전의 운영 모델(model_data.json)로 각 라벨을 예측 — 추론은 rf4site/model.py
    그대로(태블릿과 같은 경로). 반환: (예측 클래스 배열, 그 모델의 trained_at)."""
    sys.path.insert(0, str(OUT_PATH.parent))
    import model
    preds = []
    for _, r in df[FEATURE_ORDER].iterrows():
        feats = {c: (None if pd.isna(v) else v) for c, v in r.items()}
        preds.append(int(np.argmax(model.predict_proba(feats))))
    return np.array(preds), model._load()["trained_at"]


def main():
    args = [a for a in sys.argv[1:] if a != "--force"]
    force = "--force" in sys.argv
    db = args[0] if args else r"C:\Users\jiwon\Desktop\rf4.db"
    df = load(db)
    y = df["y"].to_numpy()
    X = df[FEATURE_ORDER].copy()

    enc = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1)
    X[CATEGORICAL] = enc.fit_transform(X[CATEGORICAL].astype(str))
    imputer = SimpleImputer(strategy="median")
    X[NUMERIC] = imputer.fit_transform(X[NUMERIC])

    # 학습 전 5-fold 교차검증으로 export 직전 성능을 한 번 더 확인(회귀 방지)
    rf_cv = RandomForestClassifier(
        n_estimators=N_ESTIMATORS, max_depth=MAX_DEPTH,
        min_samples_leaf=MIN_SAMPLES_LEAF, max_features=MAX_FEATURES,
        criterion=CRITERION, random_state=SEED, n_jobs=-1)
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=SEED)
    w = np.where(df["source"].isin(["user"]), 1.0, ADMIN_WEIGHT)
    print(f"[제보] 관리자 {int((w > 1).sum())}건(×{ADMIN_WEIGHT}) · 유저 {int((w == 1).sum())}건")
    pred = cross_val_predict(rf_cv, X, y, cv=cv, params={"sample_weight": w})
    acc = accuracy_score(y, pred)
    adj = float(np.mean(np.abs(pred - y) <= 1))
    print(f"[학습 전 검증] 표본 {len(df)}건, 정확도 {acc:.3f}, 인접(±1)정확도 {adj:.3f}")

    # 지금 모델 vs 새 모델 — 지금 모델이 학습 때 못 본 제보(그 trained_at 이후)만으로 비교.
    # 새 모델 쪽은 위 교차검증 예측이라 그 제보도 학습에 안 쓰인 상태 → 같은 조건.
    old_pred, old_at = old_model_preds(df)
    new = (df["labeled_at"] > old_at).to_numpy()
    if new.any():
        yn = y[new]
        old_acc = accuracy_score(yn, old_pred[new])
        new_acc = accuracy_score(yn, pred[new])
        print(f"[비교] 지금 모델({old_at} UTC 학습) 이후 제보 {new.sum()}건 "
              f"(라벨별 {np.bincount(yn, minlength=4).tolist()} — 비활성·탐색·활성·강한 활성)")
        print(f"  지금 모델: 정확도 {old_acc:.3f}, 인접(±1)정확도 {np.mean(np.abs(old_pred[new] - yn) <= 1):.3f}")
        print(f"  새 모델  : 정확도 {new_acc:.3f}, 인접(±1)정확도 {np.mean(np.abs(pred[new] - yn) <= 1):.3f}")
        if new_acc < old_acc and not force:
            print("[보류] 새 모델이 더 낮아 model_data.json을 그대로 둠 (그래도 쓰려면 --force)")
            return
    else:
        print(f"[비교] 지금 모델({old_at} UTC 학습) 이후 새 제보가 없음 — 비교 없이 진행")

    # 전체 데이터로 최종 모델 학습 (export용)
    rf = RandomForestClassifier(
        n_estimators=N_ESTIMATORS, max_depth=MAX_DEPTH,
        min_samples_leaf=MIN_SAMPLES_LEAF, max_features=MAX_FEATURES,
        criterion=CRITERION, random_state=SEED, n_jobs=-1)
    rf.fit(X, y, sample_weight=w)

    categories = {
        col: {cat: int(code) for code, cat in enumerate(cats)}
        for col, cats in zip(CATEGORICAL, enc.categories_)
    }
    medians = {col: float(m) for col, m in zip(NUMERIC, imputer.statistics_)}

    data = {
        "feature_order": FEATURE_ORDER,
        "numeric_features": NUMERIC,
        "categorical_features": CATEGORICAL,
        "categories": categories,
        "numeric_medians": medians,
        "n_estimators": N_ESTIMATORS,
        "trees": [export_tree(est) for est in rf.estimators_],
        "trained_on": len(df),
        "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),  # UTC, D-45 검토 항목
        "cv_accuracy": round(acc, 3),
        "cv_adjacent_accuracy": round(adj, 3),
    }
    OUT_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"[완료] {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
