"""Small serializable regularized count/rate models for NBA experiments.

Feature scaling and imputation are fit on training data only. Missingness is
represented explicitly. No evaluation outcomes enter fitted parameters.
"""
import math
import numpy as np


def numeric(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def fit_transformer(rows, names):
    if not rows or not names or len(set(names)) != len(names):
        raise ValueError('Training rows and unique feature names are required.')
    values = np.array([[np.nan if numeric(r.get(n)) is None else numeric(r[n]) for n in names] for r in rows], dtype=float)
    means, scales = [], []
    for column in values.T:
        observed = column[np.isfinite(column)]
        means.append(float(np.mean(observed)) if len(observed) else 0.)
        scale = float(np.std(observed)) if len(observed) else 1.
        scales.append(scale if scale > 1e-8 else 1.)
    return {'featureNames': list(names), 'means': means, 'scales': scales,
            'missingIndicators': True, 'trainingRows': len(rows)}


def transform(rows, fitted):
    names = fitted['featureNames']
    values = np.array([[np.nan if numeric(r.get(n)) is None else numeric(r[n]) for n in names] for r in rows], dtype=float)
    if not rows:
        return np.empty((0, 1 + 2 * len(names)))
    missing = ~np.isfinite(values)
    filled = np.where(missing, np.asarray(fitted['means']), values)
    scaled = np.clip((filled - np.asarray(fitted['means'])) / np.asarray(fitted['scales']), -10, 10)
    return np.column_stack([np.ones(len(rows)), scaled, missing.astype(float)])


def _fit_irls(features, targets, names, alpha=100., offsets=None, trials=None, family='poisson', max_iter=60):
    if len(features) != len(targets) or len(features) < 20:
        raise ValueError('At least 20 matched training observations are required.')
    if not math.isfinite(alpha) or alpha < 0:
        raise ValueError('Regularization must be finite and nonnegative.')
    y = np.asarray(targets, dtype=float)
    if not np.isfinite(y).all() or (y < 0).any():
        raise ValueError('Invalid training target.')
    t = np.ones(len(y)) if trials is None else np.asarray(trials, dtype=float)
    if t.shape != y.shape or not np.isfinite(t).all() or (t <= 0).any():
        raise ValueError('Exposure/trials must be positive, finite, and match the targets.')
    if family == 'binomial' and (y > t).any():
        raise ValueError('Made counts cannot exceed attempts.')
    offset = np.zeros(len(y)) if offsets is None else np.asarray(offsets, dtype=float)
    if offset.shape != y.shape or not np.isfinite(offset).all():
        raise ValueError('Invalid offsets.')
    normalizer = fit_transformer(features, names)
    x = transform(features, normalizer)
    beta = np.zeros(x.shape[1])
    if family == 'poisson':
        beta[0] = math.log(max(y.sum(), 1e-6) / max(np.exp(np.clip(offset, -15, 15)).sum(), 1e-6))
    penalty = np.eye(x.shape[1]) * alpha
    penalty[0, 0] = 1e-8
    converged = False

    def objective(candidate):
        eta = np.clip(x @ candidate + offset, -15, 15)
        if family == 'poisson':
            loss = np.sum(np.exp(eta) - y * eta)
        else:
            loss = np.sum(t * np.logaddexp(0, eta) - y * eta)
        return float(loss + .5 * candidate @ penalty @ candidate)

    previous = objective(beta)
    for iteration in range(max_iter):
        eta = np.clip(x @ beta + offset, -15, 15)
        if family == 'poisson':
            mu = np.exp(eta)
            weights = np.maximum(mu, 1e-6)
        else:
            probability = 1 / (1 + np.exp(-eta))
            mu = t * probability
            weights = np.maximum(t * probability * (1 - probability), 1e-6)
        gradient = x.T @ (mu - y) + penalty @ beta
        hessian = x.T @ (weights[:, None] * x) + penalty
        try:
            delta = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:
            delta = np.linalg.lstsq(hessian, gradient, rcond=None)[0]
        step = 1.
        for _ in range(20):
            candidate = beta - step * delta
            current = objective(candidate)
            if math.isfinite(current) and current <= previous + 1e-9:
                break
            step /= 2
        else:
            break
        change = float(np.max(np.abs(candidate - beta)))
        beta, previous = candidate, current
        if change < 1e-7:
            converged = True
            break
    if not np.isfinite(beta).all():
        raise ValueError('Nonfinite fitted coefficients.')
    return {'family': family, 'normalizer': normalizer, 'coefficients': beta.tolist(),
            'alpha': alpha, 'iterations': iteration + 1, 'converged': converged,
            'trainingRows': len(y), 'trainingObjective': previous}


def fit_poisson(features, targets, names, alpha=100., exposures=None):
    offsets = None
    if exposures is not None:
        values = np.asarray(exposures, dtype=float)
        if not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError('Poisson exposures must be positive and finite.')
        offsets = np.log(values)
    result = _fit_irls(features, targets, names, alpha, offsets=offsets)
    result['usesExposure'] = exposures is not None
    return result


def fit_binomial(features, made, attempted, names, alpha=100., base_probabilities=None):
    offsets = None
    if base_probabilities is not None:
        base = np.asarray(base_probabilities, dtype=float)
        if not np.isfinite(base).all() or (base <= 0).any() or (base >= 1).any():
            raise ValueError('Base probabilities must be inside (0, 1).')
        offsets = np.log(base / (1 - base))
    result = _fit_irls(features, made, names, alpha, offsets=offsets, trials=attempted, family='binomial')
    result['usesBaseOffset'] = base_probabilities is not None
    return result


def predict_glm(model, features, exposure=1., base_probability=None):
    eta = float(transform([features], model['normalizer'])[0] @ np.asarray(model['coefficients']))
    if model['family'] == 'poisson':
        exposure = numeric(exposure)
        if exposure is None or exposure < 0:
            raise ValueError('Prediction exposure must be nonnegative and finite.')
        if exposure == 0:
            return 0.
        return float(math.exp(max(-15, min(15, eta + math.log(exposure)))))
    if model.get('usesBaseOffset') and base_probability is None:
        raise ValueError('This binomial model requires its pregame baseline probability offset.')
    if base_probability is not None:
        base_probability = numeric(base_probability)
        if base_probability is None:
            raise ValueError('Base probability must be finite.')
        if not 0 < base_probability < 1:
            raise ValueError('Base probability must be inside (0,1).')
        eta += math.log(base_probability / (1 - base_probability))
    return 1 / (1 + math.exp(-max(-15, min(15, eta))))
