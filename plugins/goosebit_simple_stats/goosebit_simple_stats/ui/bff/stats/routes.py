from fastapi import APIRouter
from goosebit_simple_stats.api.v1.stats import routes

router = APIRouter(prefix="/stats")


router.add_api_route(
    "",
    routes.stats_get,
    methods=["GET"],
    dependencies=[routes.read_access],
    name="bff_stats_get",
)
