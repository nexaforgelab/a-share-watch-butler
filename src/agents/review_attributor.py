from __future__ import annotations

from typing import Any

from src.agents.base import BaseAgent
from src.agents.metrics import history_frame, return_after
from src.config import get_nested
from src.data.store import FACTOR_KEYS
from src.models import DataQualityIssue, RunContext
from src.utils import clamp, normalize_weights


class ReviewAttributor(BaseAgent):
    name = "ReviewAttributor"

    def run(self, context: RunContext, **kwargs: Any):
        result = self.result()
        hit_threshold = float(get_nested(self.config, "thresholds.hit_return_pct", 2.0))
        holding_days = int(get_nested(self.config, "backtest.holding_days", 1))
        source_run_id, prediction_date, predictions = self.store.latest_predictions(limit=10)
        if not predictions or not prediction_date:
            result.objective = {
                "status": "no_prediction",
                "message": "未找到盘前候选池预测，无法计算命中率。",
            }
            result.data_quality.append(
                DataQualityIssue(
                    field="candidate_predictions",
                    status="pending",
                    source="sqlite.candidate_predictions",
                    message="盘后复盘需要先运行盘前情报并归档候选池。",
                    alternatives=["先运行 python -m src.scheduler --task premarket --once", "导入历史预测归档"],
                )
            )
            result.ai_interpretation = {"summary": "暂无预测样本，先积累 3-5 个交易日后再做权重优化。", "label": "以上为 AI 解读"}
            return result.finish()

        returns = []
        factor_hits = {key: {"hit": 0.0, "miss": 0.0, "n": 0} for key in FACTOR_KEYS}
        hits = 0
        evaluated = 0
        for pred in predictions:
            history = self.data.get_stock_history(pred["code"], limit=20)
            result.data_quality.extend(history.issues)
            ret = None
            if history.ok:
                ret = return_after(history_frame(history.data), prediction_date, holding_days=holding_days)
            is_hit = ret is not None and ret >= hit_threshold
            if is_hit:
                hits += 1
            if ret is not None:
                evaluated += 1
            returns.append(
                {
                    "code": pred["code"],
                    "name": pred["name"],
                    "rank": pred["rank"],
                    "pred_score": pred["score"],
                    "actual_return_pct": ret,
                    "hit": bool(is_hit) if ret is not None else None,
                }
            )
            for key in FACTOR_KEYS:
                if ret is None:
                    continue
                value = float(pred.get("factors", {}).get(key, 50.0))
                bucket = "hit" if is_hit else "miss"
                factor_hits[key][bucket] += value
                factor_hits[key]["n"] += 1
        top_n = len(predictions)
        hit_rate = hits / evaluated if evaluated else None
        valid_returns = [item["actual_return_pct"] for item in returns if item["actual_return_pct"] is not None]
        avg_return = sum(valid_returns) / len(valid_returns) if valid_returns else None
        factor_effectiveness = {}
        for key, stat in factor_hits.items():
            if evaluated == 0:
                factor_effectiveness[key] = 0.0
            else:
                hit_avg = stat["hit"] / max(hits, 1)
                miss_avg = stat["miss"] / max(evaluated - hits, 1)
                factor_effectiveness[key] = round((hit_avg - miss_avg) / 100, 4)
        bias_attribution = _bias(returns, factor_effectiveness)
        record = {
            "trade_date": context.as_of.date().isoformat(),
            "source_run_id": source_run_id,
            "top_n": top_n,
            "evaluated_n": evaluated,
            "pending_n": top_n - evaluated,
            "hits": hits,
            "hit_rate": hit_rate,
            "avg_return": avg_return,
            "return_distribution": returns,
            "factor_effectiveness": factor_effectiveness,
            "bias_attribution": bias_attribution,
        }
        self.store.save_hit_rate(context.run_id, record)
        weight_update = (
            self._maybe_recalibrate(factor_effectiveness, hit_rate or 0.0)
            if evaluated
            else {"changed": False, "message": "暂无可验证实际收益，权重保持不变。"}
        )
        result.objective = {
            "source_run_id": source_run_id,
            "prediction_date": prediction_date,
            "hit_threshold_pct": hit_threshold,
            "top_n": top_n,
            "evaluated_n": evaluated,
            "pending_n": top_n - evaluated,
            "hits": hits,
            "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
            "avg_return_pct": round(avg_return, 4) if avg_return is not None else None,
            "return_distribution": returns,
            "factor_effectiveness": factor_effectiveness,
            "weight_update": weight_update,
        }
        result.ai_interpretation = {
            "summary": f"候选池可验证样本 {evaluated}/{top_n}，命中 {hits}，偏差归因已写入归档。",
            "bias_attribution": bias_attribution,
            "next_action": weight_update.get("message", "继续积累样本。"),
            "label": "以上为 AI 解读",
        }
        return result.finish()

    def _maybe_recalibrate(self, current_effectiveness: dict[str, float], hit_rate: float) -> dict[str, Any]:
        recal = get_nested(self.config, "factor_weights.recalibration", {})
        if not recal.get("enabled", True):
            return {"changed": False, "message": "权重再校准已关闭。"}
        lookback = int(recal.get("lookback_days", 20))
        min_samples = int(recal.get("min_samples", 5))
        history = self.store.recent_factor_effectiveness(lookback)
        if len(history) < min_samples:
            return {"changed": False, "message": f"样本 {len(history)}/{min_samples}，暂不调整权重。"}
        parent_version, old_weights = self.store.active_weights()
        lr = float(recal.get("learning_rate", 0.12))
        min_w = float(get_nested(self.config, "factor_weights.min_weight", 0.05))
        max_w = float(get_nested(self.config, "factor_weights.max_weight", 0.45))
        avg_eff = {key: current_effectiveness.get(key, 0.0) for key in FACTOR_KEYS}
        for row in history:
            for key, value in row.get("factor_effectiveness", {}).items():
                if key in avg_eff:
                    avg_eff[key] += float(value)
        avg_eff = {key: value / (len(history) + 1) for key, value in avg_eff.items()}
        adjusted = {}
        for key in FACTOR_KEYS:
            adjusted[key] = clamp(float(old_weights.get(key, 0.0)) * (1 + lr * avg_eff.get(key, 0.0)), min_w, max_w)
        new_weights = normalize_weights(adjusted, FACTOR_KEYS)
        delta = {key: round(new_weights[key] - old_weights.get(key, 0.0), 5) for key in FACTOR_KEYS}
        if max(abs(v) for v in delta.values()) < 0.002:
            return {"changed": False, "message": "因子有效性变化较小，权重保持不变。", "delta": delta}
        version = self.store.create_weight_version(
            new_weights,
            reason=f"盘后命中率 {hit_rate:.2%} 与近 {lookback} 日因子有效性自动再校准",
            parent_version=parent_version,
            backtest_summary={"pending": "建议运行 backtest 脚本验证新旧权重后再扩大使用。"},
        )
        return {"changed": True, "new_version": version, "parent_version": parent_version, "new_weights": new_weights, "delta": delta}


def _bias(returns: list[dict[str, Any]], effectiveness: dict[str, float]) -> list[str]:
    notes = []
    pending = [item for item in returns if item.get("hit") is None]
    if pending and len(pending) == len(returns):
        return ["暂无可验证实际收益，需等待下一交易日收盘后再计算命中率。"]
    misses = [item for item in returns if item.get("hit") is False]
    if misses:
        notes.append(f"未命中 {len(misses)} 只，需检查高分股是否受资金或技术因子失真影响。")
    weak = [key for key, value in effectiveness.items() if value < -0.02]
    strong = [key for key, value in effectiveness.items() if value > 0.02]
    if weak:
        notes.append("近期拖累因子：" + "、".join(weak))
    if strong:
        notes.append("近期有效因子：" + "、".join(strong))
    return notes or ["样本较少，暂不做强归因。"]
