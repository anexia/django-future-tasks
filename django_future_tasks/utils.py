from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models.functions import Now
from django.db.models.sql import Query


def database_now():
    """
    Return an expression for the current date and time of the database server.

    Using the database clock (instead of the clock of the local machine) keeps the timing
    consistent when several servers process the same future tasks. As an expression, it is
    evaluated as part of the query it is used in (e.g. `filter(eta__lte=database_now())`),
    without an additional query.

    Always call it as `utils.database_now()` (not imported by name), so it can be replaced
    in tests, e.g. by an expression of `timezone.now()` to make time_machine effective.
    """
    return Now()


def database_now_value(using=DEFAULT_DB_ALIAS):
    """
    Return the current date and time of the database server as `datetime`.

    Evaluates `database_now()` with a separate query. Only use it where the value itself is
    needed in Python, otherwise use the expression of `database_now()` within the query.
    """
    connection = connections[using]
    expression = database_now()
    compiler = Query(None).get_compiler(connection=connection)
    sql, params = compiler.compile(expression)

    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {sql}{connection.features.bare_select_suffix}",
            params,
        )
        value = cursor.fetchone()[0]

    # Convert the raw database value the same way Django converts DateTimeField values.
    converters = connection.ops.get_db_converters(
        expression,
    ) + expression.get_db_converters(connection)
    for converter in converters:
        value = converter(value, expression, connection)
    return value
