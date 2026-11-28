"""【旧滑窗链路】命令行训练情绪预测（时序）模型：读 prepare_timeline_dataset.py 切好的自采数据集。

正式评测已改走试次级链路（Docs/采集链路真机化_接口约定_2026-11-22.md §4.1）：
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --out CoreCode/backend/Eval/yield.json
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso
本脚本保留作参考。窗口与试次绑定时 y ≡ y_now，persistence 基线退化为满分（审查 D2），
src/use_predict/train_predict.py 的判定会注明这一点，不要据此下「模型无价值」的结论。

用法（在仓库根目录运行）：
    python CoreCode/backend/train_timeline.py DataSet/MyDataSet/timeline_sliced
    python CoreCode/backend/train_timeline.py DataSet/MyDataSet/timeline_sliced --loso --epochs 20

受试者 <3 人时必须用 --loso（留一受试者交叉验证），见 src/use_predict/train_predict.py。
"""
import argparse
import json
import logging
import sys

from src.use_predict.train_predict import train_predict, train_predict_loso

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="【旧滑窗链路】训练 blendshape 时序情绪预测模型（GRU）；正式评测用 train_trial.py")
    ap.add_argument("dataset", help="切窗数据集目录（含 meta.json + *.npz）")
    ap.add_argument("--loso", action="store_true", help="留一受试者交叉验证（受试者 <3 人时必须）")
    ap.add_argument("--epochs", type=int, default=15)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=128)
    ap.add_argument("--layers", type=int, default=1)
    args = ap.parse_args()

    print("[旧滑窗链路] 本脚本只作参考；窗口与试次绑定时 persistence 基线退化（y ≡ y_now），其判定不可用。"
          "正式评测：python CoreCode/backend/train_trial.py <trial_dataset> --task label7 --loso")
    logging.basicConfig(level=logging.INFO)
    params = {"epochs": args.epochs, "batch_size": args.batch_size, "lr": args.lr,
              "hidden": args.hidden, "layers": args.layers}
    fn = train_predict_loso if args.loso else train_predict
    print(json.dumps(fn(args.dataset, params), ensure_ascii=False, indent=1))
