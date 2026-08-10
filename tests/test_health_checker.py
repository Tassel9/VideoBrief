import pytest

from monitor.health_checker import HealthChecker


@pytest.mark.asyncio
async def test_health_checker_reports_object_store_availability():
    class Store:
        async def health_check(self):
            return {"available": True, "backend": "local"}

    result = await HealthChecker(object_store=Store())._check_object_store()

    assert result["status"] == "healthy"
    assert result["backend"] == "local"

