class AppError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def inaccessible() -> AppError:
    return AppError("INACCESSIBLE_RESOURCE", "Resource unavailable", 404)


def http_error(exc: AppError):
    from fastapi import HTTPException
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message})
