from __future__ import annotations

import numpy as np
import pytest

normalization = pytest.importorskip(
    "slap2_voltage_extraction.source_extraction.compute_voltage_dff"
)
compute_voltage_dff = normalization.compute_voltage_dff
resolve_polarity = normalization.resolve_polarity


def assert_code(exc: BaseException, code: str) -> None:
    assert getattr(exc, "code", None) == code or code in str(exc)


class TestComputeVoltageDFF:
    @pytest.mark.parametrize(
        ("indicator", "expected"),
        [
            ("ASAP7", -1),
            ("ASAP7b", -1),
            ("ASAP7y", -1),
            ("ASAP8", 1),
            ("ASAP8e", 1),
            ("ASAP7-future-variant", -1),
            ("ASAP8-future-variant", 1),
            (" asap8E ", 1),
        ],
    )
    def test_resolves_known_indicator_polarity(self, indicator: str, expected: int) -> None:
        assert resolve_polarity(indicator) == expected

    def test_explicit_polarity_supports_unknown_indicator(self) -> None:
        assert resolve_polarity("unknown", -1) == -1

    def test_explicit_polarity_must_agree_with_known_indicator(self) -> None:
        with pytest.raises(Exception) as caught:
            resolve_polarity("ASAP7", 1)
        assert_code(caught.value, "Voltage:PolarityMismatch")

    @pytest.mark.parametrize("polarity", [0, 2, -2, True, "1"])
    def test_explicit_polarity_must_be_numeric_one_or_negative_one(self, polarity: object) -> None:
        with pytest.raises(Exception) as caught:
            resolve_polarity("unknown", polarity)
        assert_code(caught.value, "Voltage:InvalidPolarity")

    @pytest.mark.parametrize("indicator", ["unknown", "", "indicator-ASAP7"])
    def test_unknown_or_ambiguous_indicator_requires_polarity(self, indicator: str) -> None:
        with pytest.raises(Exception) as caught:
            resolve_polarity(indicator)
        assert_code(caught.value, "Voltage:UnknownIndicatorPolarity")

    def test_asap8_uses_positive_polarity_formula(self) -> None:
        dff, meta = compute_voltage_dff(
            np.array([100, 110, 90], dtype=np.float32),
            np.full(3, 100, dtype=np.float32),
            "ASAP8",
        )
        np.testing.assert_allclose(dff, [0, 0.1, -0.1], atol=1e-6, rtol=0)
        assert meta == {
            "indicator_name": "ASAP8",
            "polarity": 1,
            "formula": "dff = (F - F0) / F0",
        }

    def test_asap7_uses_negative_polarity_formula(self) -> None:
        dff, meta = compute_voltage_dff(
            np.array([100, 90, 110], dtype=np.float32),
            np.full(3, 100, dtype=np.float32),
            "AsAp7y",
        )
        np.testing.assert_allclose(dff, [0, 0.1, -0.1], atol=1e-6, rtol=0)
        assert meta["polarity"] == -1
        assert meta["formula"] == "dff = (F0 - F) / F0"

    @pytest.mark.parametrize(("polarity", "raw"), [(1, 12), (-1, 8)])
    def test_explicit_polarity_for_unknown_indicator(
        self, polarity: int, raw: int
    ) -> None:
        dff, meta = compute_voltage_dff(
            np.float32(raw), np.float32(10), "unknown", polarity
        )
        np.testing.assert_allclose(dff, np.float32(0.2), atol=1e-6, rtol=0)
        assert meta["polarity"] == polarity

    def test_bad_baselines_use_median_absolute_raw_fallback(self) -> None:
        dff, _ = compute_voltage_dff(
            np.array([2, 4, 6], dtype=np.float32),
            np.array([0, np.nan, np.inf], dtype=np.float32),
            "unknown",
            1,
            "single",
        )
        np.testing.assert_allclose(dff, [-0.5, 0, 0.5], atol=1e-6, rtol=0)

    def test_all_zero_raw_uses_unit_fallback(self) -> None:
        dff, _ = compute_voltage_dff(
            np.zeros(2, dtype=np.float32),
            np.array([0, np.nan], dtype=np.float32),
            "unknown",
            1,
            "single",
        )
        np.testing.assert_array_equal(dff, np.full(2, -1, dtype=np.float32))

    def test_negative_finite_baseline_is_not_replaced(self) -> None:
        dff, _ = compute_voltage_dff(
            np.array([-12, -8], dtype=np.float32),
            np.array([-10, -10], dtype=np.float32),
            "unknown",
            1,
            "single",
        )
        np.testing.assert_allclose(dff, [0.2, -0.2], atol=1e-6, rtol=0)

    def test_raw_nan_propagates_to_output(self) -> None:
        dff, _ = compute_voltage_dff(
            np.array([10, np.nan, 12], dtype=np.float32),
            np.full(3, 10, dtype=np.float32),
            "unknown",
            1,
            "single",
        )
        np.testing.assert_allclose(dff[[0, 2]], [0, 0.2], atol=1e-6, rtol=0)
        assert np.isnan(dff[1])

    def test_output_preserves_multidimensional_shape(self) -> None:
        raw = np.arange(1, 25, dtype=np.float32).reshape((2, 3, 4))
        expected = (raw - np.float32(10)) / np.float32(10)
        dff, _ = compute_voltage_dff(
            raw, np.full(raw.shape, 10, dtype=np.float32), "unknown", 1, "single"
        )
        assert dff.shape == (2, 3, 4)
        np.testing.assert_allclose(dff, expected, atol=1e-6, rtol=0)

    @pytest.mark.parametrize(
        ("precision", "dtype"), [("single", np.float32), ("double", np.float64), ("half", np.float32)]
    )
    def test_precision_and_input_casting_behavior(self, precision: str, dtype: type[np.floating]) -> None:
        dff, _ = compute_voltage_dff(
            np.array([10, 12], dtype=np.uint16),
            np.array([10, 10], dtype=np.float64),
            "unknown",
            1,
            precision,
        )
        assert dff.dtype == dtype
        np.testing.assert_allclose(dff, [0, 0.2], atol=1e-6, rtol=0)

    def test_empty_inputs_return_empty_with_metadata(self) -> None:
        dff, meta = compute_voltage_dff(
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype=np.float32),
            "ASAP8",
            None,
            "double",
        )
        assert dff.shape == (0,)
        assert dff.dtype == np.float64
        assert meta["indicator_name"] == "ASAP8"
        assert meta["polarity"] == 1

    def test_unknown_indicator_requires_polarity(self) -> None:
        with pytest.raises(Exception) as caught:
            compute_voltage_dff(np.float32(1), np.float32(1))
        assert_code(caught.value, "Voltage:UnknownIndicatorPolarity")

    @pytest.mark.parametrize(
        ("raw", "f0"),
        [
            (np.array([[1, 2]], dtype=np.float32), np.array([[1], [2]], dtype=np.float32)),
            (np.array([[1, 2]], dtype=np.float32), np.float32(1)),
            (np.ones((2, 2), dtype=np.float32), np.ones((2, 2, 1, 2), dtype=np.float32)),
        ],
    )
    def test_size_mismatch_error(self, raw: np.ndarray, f0: np.ndarray) -> None:
        with pytest.raises(Exception) as caught:
            compute_voltage_dff(raw, f0, "ASAP8")
        assert_code(caught.value, "computeVoltageDFF:SizeMismatch")


class TestComputeVoltageDFFRegression:
    @pytest.mark.parametrize(
        ("raw", "indicator", "expected_polarity"),
        [
            (np.array([100, 110, 90], dtype=np.float32), "ASAP8", 1),
            (np.array([100, 90, 110], dtype=np.float32), "ASAP7y", -1),
        ],
    )
    def test_asap_regressions(
        self, raw: np.ndarray, indicator: str, expected_polarity: int
    ) -> None:
        dff, meta = compute_voltage_dff(
            raw, np.full(3, 100, dtype=np.float32), indicator
        )
        np.testing.assert_allclose(dff, [0, 0.1, -0.1], atol=1e-6, rtol=0)
        assert meta["polarity"] == expected_polarity
