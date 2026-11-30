import numpy as np
import pandas as pd
import scipy.stats as stats
import streamlit as st
from scipy.special import logsumexp


def score_eap_3pl(
    X,
    a,
    b,
    c,
    D=1.702,
    grid_points=401
):
    """
    Calculate EAP theta estimates and posterior SDs using the 3PL IRT model.

    X may contain NaN for unanswered / not-administered items. Those items
    are left out of the likelihood instead of being scored as wrong.
    Students with no answered items get NaN for theta and SE.
    """
    X = np.asarray(X, dtype=float)
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    c = np.asarray(c, dtype=float)

    if X.ndim != 2:
        raise ValueError("Matriks jawaban harus dua dimensi.")

    n_students, n_items = X.shape

    if n_students == 0 or n_items == 0:
        raise ValueError("Matriks jawaban tidak boleh kosong.")

    if not (len(a) == len(b) == len(c) == n_items):
        raise ValueError("Jumlah parameter tidak sama dengan jumlah soal.")

    if grid_points < 2:
        raise ValueError("grid_points minimal harus 2.")

    if D is None or not np.isfinite(D) or D <= 0:
        raise ValueError("Konstanta D harus berupa angka positif.")

    if np.isinf(X).any():
        raise ValueError("Matriks jawaban mengandung nilai tidak valid.")

    # NaN = unanswered. Everything else must be 0 or 1.
    observed = ~np.isnan(X)
    if not np.isin(X[observed], [0, 1]).all():
        raise ValueError("Jawaban hanya boleh berupa 0, 1, atau kosong.")

    valid_params = (
        np.isfinite(a)
        & np.isfinite(b)
        & np.isfinite(c)
        & (a > 0)
        & (c >= 0)
        & (c < 1)
    )

    if not valid_params.all():
        raise ValueError(
            "Parameter IRT tidak valid. Pastikan a > 0, b bernilai finite, dan 0 <= c < 1."
        )

    M = observed.astype(float)           # 1 where answered
    X_filled = np.where(observed, X, 0.0)

    theta_grid = np.linspace(-4.0, 4.0, grid_points)
    log_prior = stats.norm.logpdf(theta_grid, loc=0, scale=1)

    z = D * a[:, None] * (theta_grid[None, :] - b[:, None])
    logistic_prob = stats.logistic.cdf(z)
    P = c[:, None] + (1.0 - c[:, None]) * logistic_prob
    P = np.clip(P, 1e-12, 1.0 - 1e-12)

    log_P = np.log(P)
    log_Q = np.log1p(-P)

    # Only answered items contribute to the likelihood.
    log_L = X_filled @ log_P + ((1.0 - X_filled) * M) @ log_Q
    log_posterior = log_L + log_prior[None, :]

    log_normalizer = logsumexp(log_posterior, axis=1, keepdims=True)
    posterior = np.exp(log_posterior - log_normalizer)

    theta_eap = np.sum(posterior * theta_grid[None, :], axis=1)
    variance = np.sum(
        posterior * (theta_grid[None, :] - theta_eap[:, None]) ** 2,
        axis=1
    )
    se_eap = np.sqrt(np.maximum(variance, 0.0))

    # No answered items -> no information, return NaN instead of the prior mean.
    no_data = M.sum(axis=1) == 0
    theta_eap[no_data] = np.nan
    se_eap[no_data] = np.nan

    return theta_eap, se_eap


def process_nilai(
    df_resp,
    subtest_configs,
    resp_id_map,
    raw_q_cols,
    test_taker_col,
    cabang_col_name,
    D,
    TARGET_MEAN,
    TARGET_SD,
    MIN_SCORE,
    MAX_SCORE
) -> pd.DataFrame:
    """
    Processes and calculates IRT 3PL scores across all configured parameter sets
    and returns a combined student results DataFrame.

    Unanswered items (blank / non 0-1 values) are excluded from scoring rather
    than counted as wrong. Problems with the data are reported with st.warning
    or st.error instead of being skipped silently.
    """
    valid_mask = df_resp[test_taker_col].notna() & df_resp[test_taker_col].astype(str).str.strip().ne("")
    df_results = pd.DataFrame({
        "Nama": df_resp.loc[valid_mask, test_taker_col],
        "Cabang": df_resp.loc[valid_mask, cabang_col_name]
    }).reset_index(drop=True)

    df_resp_valid = df_resp.loc[valid_mask].reset_index(drop=True)
    scoring_success = False

    for config in subtest_configs:
        label = config["label"]
        df_p = config["df_param"].copy()

        # --- Duplicate IDs in the parameter table -------------------------
        dup_param = df_p["Clean_ID"][df_p["Clean_ID"].duplicated()].unique().tolist()
        if dup_param:
            st.warning(
                f"[{label}] ID duplikat di tabel parameter (baris pertama dipakai): "
                f"{dup_param}"
            )
            df_p = df_p.drop_duplicates(subset="Clean_ID", keep="first")

        param_id_set = set(df_p["Clean_ID"])

        # --- Match response columns to parameter IDs -----------------------
        matched_q_cols = []
        seen_ids = set()
        dup_resp_cols = []
        for col in raw_q_cols:
            pid = resp_id_map.get(col)
            if pid in param_id_set:
                if pid in seen_ids:
                    dup_resp_cols.append(col)
                    continue
                seen_ids.add(pid)
                matched_q_cols.append(col)

        if dup_resp_cols:
            st.warning(
                f"[{label}] Kolom jawaban dengan ID soal ganda diabaikan: {dup_resp_cols}"
            )

        if not matched_q_cols:
            st.warning(f"[{label}] Tidak ada kolom jawaban yang cocok dengan parameter.")
            continue

        # --- Parameter IDs that have no response column --------------------
        missing_in_resp = sorted(param_id_set - seen_ids)
        if missing_in_resp:
            st.warning(
                f"[{label}] {len(missing_in_resp)} soal ada di parameter tetapi tidak "
                f"ada di data jawaban: {missing_in_resp}"
            )

        matched_param_ids = [resp_id_map[col] for col in matched_q_cols]
        df_p_aligned = df_p.set_index("Clean_ID").loc[matched_param_ids].copy()

        a = pd.to_numeric(df_p_aligned["Discrimination"], errors="coerce").to_numpy(dtype=float)
        b = pd.to_numeric(df_p_aligned["Difficulty"], errors="coerce").to_numpy(dtype=float)
        c = pd.to_numeric(df_p_aligned["Guessing"], errors="coerce").to_numpy(dtype=float)

        valid_params = (
            np.isfinite(a) & np.isfinite(b) & np.isfinite(c) & (a > 0) & (c >= 0) & (c < 1)
        )

        if not valid_params.all():
            bad_ids = [pid for pid, ok in zip(matched_param_ids, valid_params) if not ok]
            st.error(
                f"[{label}] Subtes dilewati karena parameter tidak valid pada soal: {bad_ids}. "
                f"Pastikan a > 0, b finite, dan 0 <= c < 1."
            )
            continue

        # --- Responses: keep blanks as NaN, never as 0 ---------------------
        response_df = df_resp_valid[matched_q_cols].apply(pd.to_numeric, errors="coerce")
        X = response_df.to_numpy(dtype=float)

        # Anything that is not 0 or 1 is treated as unanswered.
        invalid_cells = ~np.isnan(X) & ~np.isin(X, [0, 1])
        if invalid_cells.any():
            st.warning(
                f"[{label}] {int(invalid_cells.sum())} sel jawaban bukan 0/1 dan "
                f"diperlakukan sebagai tidak dijawab."
            )
            X[invalid_cells] = np.nan

        if X.shape[0] == 0:
            continue

        n_blank = int(np.isnan(X).sum())
        if n_blank:
            st.info(
                f"[{label}] {n_blank} sel jawaban kosong dikeluarkan dari perhitungan "
                f"(tidak dihitung salah)."
            )

        try:
            theta_estimates, se_estimates = score_eap_3pl(
                X=X, a=a, b=b, c=c, D=D, grid_points=401
            )

            answered = (~np.isnan(X)).sum(axis=1).astype(int)
            raw_scores = np.nansum(X, axis=1).astype(int)

            # Standardize theta within this group so the mean is TARGET_MEAN
            # and the SD is TARGET_SD. NaN (no answers) is ignored.
            theta_mean = np.nanmean(theta_estimates)
            theta_sd = np.nanstd(theta_estimates)

            if not np.isfinite(theta_sd) or theta_sd == 0:
                st.warning(
                    f"[{label}] Theta tidak bervariasi (SD = 0); semua skor diset ke "
                    f"TARGET_MEAN."
                )
                theta_z = np.where(np.isnan(theta_estimates), np.nan, 0.0)
            else:
                theta_z = (theta_estimates - theta_mean) / theta_sd

            scaled_scores = np.clip(
                TARGET_MEAN + TARGET_SD * theta_z, MIN_SCORE, MAX_SCORE
            )
            scaled_scores = np.round(scaled_scores, 2)  # NaN stays NaN

            n_no_answer = int((answered == 0).sum())
            if n_no_answer:
                st.warning(
                    f"[{label}] {n_no_answer} peserta tidak menjawab satu pun soal; "
                    f"skor dikosongkan."
                )

            df_results[f"Jumlah Dijawab ({label})"] = answered
            df_results[f"Jumlah Benar ({label})"] = raw_scores
            df_results[f"Theta ({label})"] = np.round(theta_estimates, 4)
            df_results[f"SE ({label})"] = np.round(se_estimates, 4)
            df_results[f"Skor IRT ({label})"] = scaled_scores

            scoring_success = True

        except Exception as e:
            st.error(f"Gagal menghitung skor untuk parameter {label}: {e}")

    if not scoring_success:
        return pd.DataFrame()

    return df_results