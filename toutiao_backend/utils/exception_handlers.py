"""
exception_handler

author:Arigardo
2026/9/22
"""

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError,IntegrityError

from utils.exception import http_exception_handler, integrity_error_handler, sqlalchemy_error_handler, general_exception_handler


def register_exception_handlers(app):
    '''
    注册全局异常处理，子类在前，父类在后，具体再前，抽象在后
    :param app:
    :return:
    '''
    app.add_exception_handler(HTTPException, http_exception_handler)    # 业务
    app.add_exception_handler(IntegrityError,integrity_error_handler)   #数据完整性约束
    app.add_exception_handler(SQLAlchemyError, sqlalchemy_error_handler)     #数据库
    app.add_exception_handler(Exception,general_exception_handler)      #兜底


