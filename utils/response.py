"""
response

author:Arigardo
2026/9/22
"""
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder

def success_response(message: str="success", data=None):
    content = {
        "code": 200,
        "message": message,
        "data": data
    }

    # 目标：将任何的 Fastapi、pydantic、orm对象都要正常响应 → code、message、data
    return JSONResponse(content=jsonable_encoder(content))




