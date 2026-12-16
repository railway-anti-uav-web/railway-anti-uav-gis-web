"""同一时刻比较飞手转离与返航两种假设，不修改原任务、航迹和回执。"""

from ..common import DT, Vec2
from ..pilot import Response
from ..trajectory import advance_route
from .rolling import predict_60s


def predict_pilot(work, state, wind, sections, trains, *, now: float, goal: Vec2, speed: float,
                  delay: float) -> dict:
    """先沿当前路线经过响应时延，再用原飞手模型外推。两段共享风况、列车和起始资源。"""
    wait = round(delay / DT)
    redirect = Response(now, 0).redirect(now + delay, goal, speed)

    def step(task, position, vector):
        """只推进本次试算的局部状态。等待区间按原作业更新资源，响应后切换预测分支。"""
        nonlocal wait
        if wait > 0:
            wait -= 1
            return advance_route(task, position, vector)
        return redirect.prediction_step(task, position, vector)

    prediction = predict_60s(work, state, wind, sections, trains, source_sec=now, step=step)
    return {field: prediction[field] for field in (
        "computedAtSec", "pathLL", "secSamples", "ttc100", "ttc30", "minDist", "trainConflict")}
