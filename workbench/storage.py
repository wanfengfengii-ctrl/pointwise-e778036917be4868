import sqlite3
from contextlib import contextmanager


class DomainError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def identifier(value, name):
    if not isinstance(value, str) or not value.isprintable() or value.strip() != value:
        raise DomainError('invalid_input', f'{name} must be a nonempty printable identifier')
    return value


def integer(value, name):
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise DomainError('invalid_input', f'{name} must be a nonnegative SQLite integer')
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise DomainError('invalid_input', f'{name} must be a JSON boolean')
    return value


def open_database(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    return db


def initialize_database(db, schemas):
    try:
        db.executescript('BEGIN IMMEDIATE;\n' + '\n'.join(schemas) + '\nCOMMIT;')
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


@contextmanager
def transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield db
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
