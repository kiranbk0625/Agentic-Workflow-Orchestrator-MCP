"""Unit tests for the weather tool. The network is mocked; no internet or DB needed."""
import httpx
import pytest
from pydantic import ValidationError

import weather


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "daily": {
                "time": ["2026-11-27", "2026-11-28", "2026-11-29"],
                "precipitation_sum": [45.0, 12.0, 0.0],
                "precipitation_probability_max": [95, 65, 10],
                "wind_speed_10m_max": [30.0, 18.0, 9.0],
            }
        },
    )


async def test_forecast_flags_risk_levels():
    result = await weather.get_weather_forecast("Chennai", client=_client(_ok_handler))
    assert result["available"] is True
    risks = [d["disruption_risk"] for d in result["forecast"]]
    assert risks == ["high", "medium", "low"]


async def test_city_is_case_insensitive():
    result = await weather.get_weather_forecast("cHeNnAi", client=_client(_ok_handler))
    assert result["city"] == "Chennai"


async def test_unknown_city_is_rejected():
    with pytest.raises(ValidationError):
        await weather.get_weather_forecast("Atlantis", client=_client(_ok_handler))


async def test_url_injection_in_city_is_rejected():
    with pytest.raises(ValidationError):
        await weather.get_weather_forecast("http://evil.example/x", client=_client(_ok_handler))


async def test_http_error_returns_unavailable_not_crash():
    def boom(request):
        return httpx.Response(503)

    result = await weather.get_weather_forecast("Chennai", client=_client(boom))
    assert result["available"] is False
    assert "failed" in result["error"].lower()


async def test_malformed_response_returns_unavailable():
    def bad(request):
        return httpx.Response(200, json={"unexpected": True})

    result = await weather.get_weather_forecast("Chennai", client=_client(bad))
    assert result["available"] is False


async def test_null_values_are_treated_as_zero():
    def nulls(request):
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": ["2026-11-27"],
                    "precipitation_sum": [None],
                    "precipitation_probability_max": [None],
                    "wind_speed_10m_max": [5.0],
                }
            },
        )

    result = await weather.get_weather_forecast("Salem", client=_client(nulls))
    assert result["forecast"][0]["disruption_risk"] == "low"


@pytest.mark.parametrize(
    "mm,prob,expected",
    [(30, 0, "high"), (15, 80, "high"), (10, 0, "medium"), (0, 60, "medium"), (5, 20, "low")],
)
def test_risk_thresholds(mm, prob, expected):
    assert weather._risk(mm, prob) == expected
