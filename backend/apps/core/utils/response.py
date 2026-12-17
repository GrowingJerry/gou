"""统一响应包：所有 API 视图返回 {"code", "message", "data"} 结构。"""


def api_response(code=0, message="ok", data=None):
    return {
        "code": code,
        "message": message,
        "data": data,
    }
