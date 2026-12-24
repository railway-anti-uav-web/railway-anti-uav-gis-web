"""汇总作业、评价、计划、空间、列车和连续演练接口，由 backend.main 统一挂载路径前缀。"""

from fastapi import APIRouter

from .detector_routes import router as detector_router
from .engine_routes import router as engine_router
from .lake_routes import router as lake_router
from .monitor_routes import router as monitor_router
from .phase3 import router as phase3_router
from .plan_routes import router as plan_router
from .sandbox_routes import router as sandbox_router
from .spatial_routes import router as spatial_router
from .toksim_routes import router as toksim_router
from .work_routes import router as work_router

router = APIRouter()
router.include_router(detector_router)
router.include_router(phase3_router)
router.include_router(work_router)
router.include_router(engine_router)
router.include_router(lake_router)
router.include_router(monitor_router)
router.include_router(plan_router)
router.include_router(sandbox_router)
router.include_router(spatial_router)
router.include_router(toksim_router)
