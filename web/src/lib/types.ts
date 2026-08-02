// Supabase のビューが返す形(db/005_web_views_rls.sql と対応)

export type SectorScore = {
  sector: string;
  score: number;
  num_judges: number;
  /** true のとき、対数オッズ重みではなく確信度をそのまま重みに使っている
   *  (src/aggregate.py の既知の簡略化。判定履歴が溜まるまでこちら) */
  used_fallback: boolean;
};

export type WeeklyPrediction = {
  week_start: string;          // "YYYY-MM-DD"
  macro_phase: string | null;
  sector_ranking: SectorScore[];
  narrative_text: string | null;
  narrative_model: string | null;
  observed_at: string;
};

export type Judgment = {
  week_start: string;
  sector: string;
  perspective: "fundamental" | "technical" | "sentiment";
  model: string;
  direction: "bullish" | "bearish" | "neutral" | null;
  confidence: number | null;
  rationale: string | null;
  /** "failed" は棄権(neutral)ではなくAPI失敗。混同すると p_i が歪む(6-7節) */
  status: "success" | "failed";
};

export type SectorIndexPoint = {
  week_start: string;
  sector: string;
  index_value: number;
  num_constituents: number;
  num_missing: number;
};
