"""Базовый алгоритм суррогатной оптимизации SvF (самостоятельная реализация).

Идея: если вычисление целевой функции F(alpha), например ошибки
кросс-валидации, дорого, строим по уже вычисленным значениям локальный
квадратичный полином P(alpha) и предлагаем следующую точку по минимуму P.

Основные этапы одной итерации:
    1. Выбрать лучшую из всех ранее проверенных точек alpha_best.
    2. Аппроксимировать F квадратичным полиномом методом взвешенных МНК.
    3. Найти минимум полинома в локальной области радиуса s.
    4. Вычислить настоящую функцию F в предложенной точке.
    5. Обновить историю и адаптировать параметры модели и радиус s.

Ограничение задачи: alpha_i >= 0 для всех координат.

Установка: pip install numpy scipy
Пример запуска: python svf_surrogate.py

ВАЖНО: эвристики изменения радиуса, определения «зигзага» и настройки
параметров — авторский выбор для данного примера, а не дословное
воспроизведение исходного SvFlib/SurMin.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable
import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy.optimize import minimize


# Структура результата. Храним не только оптимум, но и историю,
# чтобы можно было анализировать сходимость и строить графики.
@dataclass
class SvFResult:
    """Результат минимизации и накопленная статистика по итерациям.

    x, fun       — лучшая точка и значение исходной (не суррогатной) функции;
    nfev         — число вычислений исходной функции, включая инициализацию;
    history_x/y  — все опробованные точки и соответствующие значения F;
    best_values  — лучшее значение после каждого нового измерения;
    step_radii   — использованные радиусы локального поиска;
    mus, ws      — история параметров регуляризации и весов;
    message      — причина завершения работы.
    """
    x: NDArray[np.float64]
    fun: float
    nfev: int
    history_x: NDArray[np.float64]
    history_y: NDArray[np.float64]
    best_values: NDArray[np.float64]
    step_radii: NDArray[np.float64]
    mus: NDArray[np.float64]
    ws: NDArray[np.float64]
    message: str


@dataclass
class SvFOptimizer:
    """Minimize a costly scalar objective f(x) for x >= 0.

    The surrogate is quadratic with weighted least squares and a penalty on
    quadratic terms only. s is an L2 trust-region radius around the best x.

    Assumptions where the paper is not prescriptive:
    - small coordinate-wise initial perturbations;
    - bounded trust-region SLSQP solve;
    - heuristic step-size growth/shrinkage;
    - oscillation detection using consecutive opposite step directions;
    - coordinate search of mu and w via prediction error at the new point.
    """
    # Все размеры радиуса и координат заданы в исходных единицах alpha.
    # Внутри построения полинома координаты безразмерно масштабируются.
    max_iter: int = 60                    # максимум основных итераций
    initial_radius: float = 0.3           # начальное s: радиус области доверия
    min_radius: float = 1e-7              # минимально допустимое s
    max_radius: float = 10.0              # максимально допустимое s
    initial_perturbation: float = 0.05    # начальные возмущения координат
    mu: float = 1e-4                      # штраф за квадратичные коэффициенты
    w: float = 1.0                       # скорость убывания весов с расстоянием
    parameter_change: float = 0.001       # относительный шаг 0.1% для mu и w
    parameter_updates: int = 25          # число циклов подстройки mu и w
    warmup: int = 4                      # итерации до включения адаптации
    tolerance: float = 1e-8              # порог малого улучшения F
    random_state: int = 7                # зарезервирован; случайность не используется
    verbose: bool = False                # вывод промежуточных результатов

    def _features(self, X: NDArray[np.float64]):
        """Матрица признаков для полного полинома второй степени.

        Для двух переменных строка матрицы равна:
            [z1², z1*z2, z2², z1, z2, 1].
        В общем случае число квадратичных членов = d(d+1)/2.

        Таким образом, для коэффициентов c имеем P(z) = A(z) @ c.
        Здесь z — обычно нормированные координаты, а не сама alpha.
        """
        n, dim = X.shape
        # Учитываем каждую пару i<=j ровно один раз:
        # диагональные пары дают z_i², остальные — смешанные z_i*z_j.
        pairs = [(i, j) for i in range(dim) for j in range(i, dim)]
        # Normalize around the best point and use the trust radius to improve
        # conditioning. This only changes the polynomial's parametrization.
        q = np.column_stack([X[:, i] * X[:, j] for i, j in pairs])
        return np.column_stack((q, X, np.ones(n))), len(pairs)

    def _fit(self, X: NDArray[np.float64], y: NDArray[np.float64],
             center: NDArray[np.float64], radius: float,
             mu: float, w: float):
        """Построить локальную квадратичную аппроксимацию по истории.

        X: точки alpha^(nu), y: значения F(alpha^(nu)).
        center: лучшая ранее найденная точка alpha_best.

        Используем z^(nu) = (alpha^(nu)-center)/scale, где scale ~ s.
        Вес для наблюдения nu: rho_nu = exp(-w*||z^(nu)||_2).

        Решается регуляризованная задача:
            min_c  SUM_nu rho_nu * (P(z^(nu);c) - y_nu)^2
                   + mu * SUM_(квадр. коэффициенты c_j) c_j².

        Линейные и свободный коэффициенты здесь НЕ штрафуются.
        Эта функция возвращает коэффициенты полинома и его масштаб.

        Замечание: в этой реализации расстояния нормированы на scale;
        смысл численного значения w зависит от текущего радиуса s.
        """
        scale = max(radius, self.min_radius)
        Z = (X - center) / scale
        A, nq = self._features(Z)
        # Normalized distances help keep exp(-w*d) well behaved.
        distance = np.linalg.norm(Z, axis=1)
        weight = np.exp(-np.clip(w * distance, 0, 700))
        # При умножении каждой строки на sqrt(rho) обычный МНК
        # становится эквивалентен взвешенному МНК.
        sw = np.sqrt(weight)
        # Регуляризация реализована дополнительными строками матрицы.
        # Для квадратичных членов там стоит sqrt(mu), для остальных 0.
        pen = np.zeros(A.shape[1]); pen[:nq] = np.sqrt(mu)
        augmented_A = np.vstack((A * sw[:, None], np.diag(pen)))
        augmented_y = np.r_[y * sw, np.zeros(A.shape[1])]
        # SVD least squares is stable even when N < number of coefficients.
        coef = np.linalg.lstsq(augmented_A, augmented_y, rcond=1e-12)[0]
        return coef, scale

    def _predict(self, x: NDArray[np.float64], coef: NDArray[np.float64],
                 center: NDArray[np.float64], scale: float):
        """Предсказать P(alpha) без нового вызова дорогостоящей F(alpha)."""
        A, _ = self._features(((x - center) / scale).reshape(1, -1))
        return float(A[0] @ coef)

    def _candidate(self, coef, center, scale, radius):
        """Найти кандидата по минимуму суррогатного полинома.

        Ограничения:
            alpha_i >= 0,
            ||alpha - center||_2 <= radius.

        Переходим к z = (alpha-center)/radius: ||z||_2 <= 1,
        и ищем минимум методом SLSQP с несколькими начальными точками.

        Мультистарт нужен потому, что квадратичный полином может быть
        невыпуклым и локальный решатель не гарантирует глобальный минимум.
        """
        dim = len(center)
        # Optimize in scaled coordinate z = (x - center)/radius.
        def objective(z):
            A, _ = self._features(z.reshape(1, -1))
            return float(A[0] @ coef)

        # В нормированных координатах alpha_i >= 0 превращается
        # в z_i >= -center_i/radius. Предел -1 также следует из ||z||<=1.
        bounds = [(-min(1.0, center[i] / radius), 1.0) for i in range(dim)]
        constraint = {'type': 'ineq', 'fun': lambda z: 1.0 - float(z @ z),
                      'jac': lambda z: -2.0 * z}
        # Сначала пробуем центр, затем допустимые осевые направления.
        # Это улучшает поиск минимума у границы локального шара.
        starts = [np.zeros(dim)]
        for i in range(dim):
            for sign in [-1, 1]:
                z = np.zeros(dim); z[i] = sign
                if z[i] >= bounds[i][0]:
                    starts.append(z)
        # Multiple starts protect against indefinite quadratics.
        candidates = []
        for z0 in starts:
            ans = minimize(objective, z0, method='SLSQP', bounds=bounds,
                           constraints=[constraint],
                           options={'maxiter': 200, 'ftol': 1e-11})
            z = np.asarray(ans.x, dtype=float)
            if np.all(np.isfinite(z)) and np.linalg.norm(z) <= 1 + 1e-6:
                candidates.append((objective(z), z))
        if not candidates:
            return center.copy()
        z = min(candidates, key=lambda v: v[0])[1]
        return np.maximum(0, center + radius * z)

    def _adapt_parameters(self, X, y, center, radius, mu, w):
        """Эвристически подстроить mu и w по точности суррогата.

        При фиксированном одном параметре для другого сравниваем:
            текущий, текущий*(1+delta), текущий/(1+delta),
        где delta = parameter_change.
        Выбираем вариант с минимальной абсолютной ошибкой P-F в
        ПОСЛЕДНЕЙ измеренной точке. Повторяем несколько циклов.

        Важно: это ошибка на точке, которая уже участвует в подгонке;
        это не независимая cross-validation самого суррогата.
        """
        # Compare approximation error at the most recently evaluated point.
        # Coordinate steps use 0.1% multiplicative updates as in the paper.
        def error(m, ww):
            coef, sc = self._fit(X, y, center, radius, m, ww)
            return abs(self._predict(X[-1], coef, center, sc) - y[-1])

        for k in range(self.parameter_updates):
            for which in ('mu', 'w'):
                current = mu if which == 'mu' else w
                candidates = [current,
                              current * (1 + self.parameter_change),
                              current / (1 + self.parameter_change)]
                scores = []
                for v in candidates:
                    m, ww = (v, w) if which == 'mu' else (mu, v)
                    scores.append(error(m, ww))
                chosen = candidates[int(np.argmin(scores))]
                if which == 'mu':
                    mu = float(np.clip(chosen, 1e-12, 1e6))
                else:
                    w = float(np.clip(chosen, 1e-8, 1e3))
        return mu, w

    def minimize(self, function: Callable[[NDArray[np.float64]], float],
                 x0: ArrayLike) -> SvFResult:
        """Запустить оптимизацию исходной функции F(alpha).

        function — функция из вектора alpha в одно действительное число.
        x0       — начальная допустимая точка (alpha_i >= 0).
        Результат SvFResult включает историю ВСЕХ реальных вызовов F.

        Проверка входных аргументов позволяет избежать неявных ошибок
        при построении суррогата и численной минимизации.
        """
        x0 = np.asarray(x0, dtype=float).reshape(-1)
        if x0.size == 0 or not np.all(np.isfinite(x0)) or np.any(x0 < 0):
            raise ValueError('x0 must be a finite, nonempty, nonnegative vector')
        if self.initial_radius <= 0 or self.mu <= 0 or self.w < 0:
            raise ValueError('initial_radius, mu must be positive; w nonnegative')
        if self.max_iter < 0:
            raise ValueError('max_iter must be nonnegative')

        # Этап 1. Начальный эксперимент: значение F в исходной точке.
        # Списки X и y сохраняют всю накопленную информацию; старые
        # оценки функции не пересчитываются заново.
        X = [x0.copy()]
        def evaluate(x):
            value = float(function(np.asarray(x, dtype=float).copy()))
            if not np.isfinite(value):
                raise ValueError('objective returned a non-finite value')
            return value
        y = [evaluate(x0)]
        if self.verbose:
                print(f'iter=  Start  f_best={y[-1]:.8g} '
                      f'args={x0}' )

        # n+1 starting points, generated by coordinate perturbations.
        for i in range(x0.size):
            x = x0.copy()
            delta = self.initial_perturbation * max(1.0, abs(x0[i]))
            x[i] = x0[i] + delta
            X.append(x); y.append(evaluate(x))
            if self.verbose:
                print(f'iter=  0{i}  f_best={y[-1]:.8g} '
                      f'args={x}' )

        # Этап 2. Начальные управляющие параметры и накопители истории.
        # best_values начинается с лучшего из n+1 стартовых измерений.
        radius = float(self.initial_radius)
        mu, w = float(self.mu), float(self.w)
        radii, mus, ws = [], [], []
        best_values = [min(y)]
        recent_steps = []
        oscillations = 0
        message = 'Maximum iterations reached'

        # Этап 3. Основной итерационный цикл: модель -> кандидат -> F.
        for iteration in range(self.max_iter):
            xx, yy = np.asarray(X), np.asarray(y)
            ibest = int(np.argmin(yy))
            best = xx[ibest].copy()
            best_y = float(yy[ibest])
            # Строим локальную модель из ВСЕХ накопленных точек.
            # Близкие к best получают больший вес.
            coef, scale = self._fit(xx, yy, best, radius, mu, w)
            candidate = self._candidate(coef, best, scale, radius)

            # Optional valley-following mode for repeated zigzag movements.
            if oscillations >= 2 and len(recent_steps) >= 3:
                direction = np.mean(np.asarray(recent_steps[-3:]), axis=0)
                norm = np.linalg.norm(direction)
                if norm > 1e-12:
                    candidate = np.maximum(0, best + radius * direction / norm)
                    oscillations = 0

            if np.linalg.norm(candidate - best) < self.min_radius:
                # A tiny move can be a surrogate artifact. Try an exploratory
                # feasible step rather than re-evaluating the same point.
                i = iteration % len(best)
                candidate = best.copy()
                candidate[i] += min(radius, self.max_radius)
            # Наиболее дорогая часть алгоритма: один НОВЫЙ вызов F.
            # Суррогат помогает выбрать точку, но сравниваем мы всегда
            # истинные значения F, а не прогнозы P.
            candidate_y = evaluate(candidate)
            X.append(candidate.copy()); y.append(candidate_y)
            best_values.append(min(best_y, candidate_y))
            radii.append(radius); mus.append(mu); ws.append(w)

            # Отслеживаем последовательность перемещений. Если направления
            # часто почти противоположны (cos угла < -0.7), это может
            # свидетельствовать о зигзагообразном движении по узкому оврагу.
            step = candidate - best
            if recent_steps and np.linalg.norm(step) > 1e-12:
                prior = recent_steps[-1]
                denom = np.linalg.norm(prior) * np.linalg.norm(step)
                if denom > 1e-12 and np.dot(prior, step) / denom < -0.7:
                    oscillations += 1
                else:
                    oscillations = 0
            recent_steps.append(step)

            if self.verbose:
                print(f'iter={iteration + 1:3d}  f_best={best_values[-1]:.8g} '
                      f'f_new={candidate_y:.8g}  args={candidate}  s={radius:.3g} '
                      f'mu={mu:.3g}  w={w:.3g}' )

            # Don't declare convergence solely on an unsuccessful candidate.
            if candidate_y < best_y and abs(candidate_y - best_y) < self.tolerance:
                message = 'Improvement is below tolerance'
                break

            # Этап 4. Адаптация: после прогрева подстраиваем параметры
            # модели и расширяем локальный шар при успешном шаге,
            # либо уменьшаем при неуспешном. Множители 1.25/0.65/1.6
            # выбраны эвристически (не являются точными формулами статьи).
            if iteration >= self.warmup:
                xx_new, yy_new = np.asarray(X), np.asarray(y)
                new_best = xx_new[int(np.argmin(yy_new))]
                mu, w = self._adapt_parameters(xx_new, yy_new, new_best, radius, mu, w)
                radius *= 1.25 if candidate_y < best_y else 0.65
            else:
                radius *= 1.6
            radius = float(np.clip(radius, self.min_radius, self.max_radius))
            if radius <= self.min_radius and candidate_y >= best_y:
                message = 'Trust-region radius reached its lower bound'
                break

        # Этап 5. Выдаем лучшую из действительно вычисленных точек.
        # Никакая прогнозная точка не считается оптимумом без проверки F.
        xx, yy = np.asarray(X), np.asarray(y)
        ibest = int(np.argmin(yy))
        return SvFResult(x=xx[ibest].copy(), fun=float(yy[ibest]),
                         nfev=len(y), history_x=xx, history_y=yy,
                         best_values=np.asarray(best_values),
                         step_radii=np.asarray(radii), mus=np.asarray(mus),
                         ws=np.asarray(ws), message=message)


if __name__ == '__main__':
    # Функция Розенброка (Rosenbrock function) — классическая тестовая функция для проверки алгоритмов численной оптимизации. 
    # Её также называют банановой функцией из-за характерной формы узкого изогнутого оврага.
    # Демонстрация на функции с узким криволинейным оврагом.
    # Глобальный минимум на допустимой области: alpha=(1,1), F=0.
    # Такая функция помогает проверить, справляется ли метод с оврагом.
    def cv_error(alpha):
#        x, y, z = alpha
        x, y = alpha
 #       return (1 - x)**2 + 50 * (y - x*x)**2 + (z+1)**4      #ABC
        return (1 - x)**2 + 50 * (y - x*x)**2

    optimizer = SvFOptimizer(max_iter=60, initial_radius=0.03,
                             mu=1e-4, w=1.0, verbose=True)
 #   result = optimizer.minimize(cv_error, x0=[0.6, 0.4, 3])     #ABC
    result = optimizer.minimize(cv_error, x0=[0.6, 0.4])
    print('\nBest alpha:', result.x)
    print('Best CV error:', result.fun)
    print('Function evaluations:', result.nfev)
    print('Stop reason:', result.message)
