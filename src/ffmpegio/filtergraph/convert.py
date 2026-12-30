from __future__ import annotations

from typing import TYPE_CHECKING

from .. import filtergraph as fgb
from . import utils as filter_utils
from .abc import FilterGraphObject
from .exceptions import FiltergraphInvalidExpression

if TYPE_CHECKING:
    from .chains import Chain
    from .filters import Filter
    from .graphs import Graph


def as_filter(filter_spec: str | FilterGraphObject) -> Filter:
    """convert the input to a filter

    :param filter_spec: filtergraph expression or object.
    :return: :py:class:`Filter` object interpretation of :code:`filter_spec`. No copy is performed if the input is
             already a :py:class:`Filter` and :code:`copy=False`.

    If the input is a :py:class:`Chain` or :py:class:`Graph` object with more than one filter element, this function
    will raise a :code:`FiltergraphConversionError` exception.

    If the input expression could not be parsed, :code:`FiltergraphInvalidExpression` will be raised.
    """

    try:
        return (
            filter_spec
            if isinstance(filter_spec, fgb.Filter)
            else fgb.Filter(filter_spec)
        )
    except Exception as e:
        raise FiltergraphInvalidExpression from e


def as_filterchain(filter_specs: str | FilterGraphObject, copy: bool = False) -> Chain:
    """Convert the input to a filter chain

    :param filter_spec: filtergraph expression or object.
    :param copy: True to copy even if the input is a Filter object.
    :return: :code:`Chain` object interpretation of :code:`filter_spec`. No copy is performed if the input is
             already a :code:`Chain` and :code:`copy=False`.

    If the input is a :code:`Graph` object with more than one filter chain, this function
    will raise a :code:`FiltergraphConversionError` exception.

    If the input expression could not be parsed, :code:`FiltergraphInvalidExpression` will be raised.
    """

    return (
        filter_specs
        if not copy and isinstance(filter_specs, fgb.Chain)
        else fgb.Chain(filter_specs)
    )


def as_filtergraph(filter_specs: str | FilterGraphObject, copy: bool = False) -> Graph:
    """Convert the input to a filter graph

    :param filter_spec: filtergraph expression or object.
    :param copy: True to copy even if the input is a Filter object.
    :return: :code:`Graph` object interpretation of :code:`filter_spec`. No copy is performed if the input is
             already a :code:`Graph` and :code:`copy=False`.

    If the input expression could not be parsed, :code:`FiltergraphInvalidExpression` will be raised.
    """

    return (
        filter_specs
        if not copy and isinstance(filter_specs, fgb.Graph)
        else fgb.Graph(filter_specs)
    )


def as_filtergraph_object(
    filter_specs: str | FilterGraphObject, copy: bool = False
) -> FilterGraphObject:
    """Convert the input to a filter graph object

    :param filter_spec: filtergraph expression or object.
    :param copy: True to copy even if the input is a Filter object.
    :return: Depending on the complexity of the :code:`filter_spec`,
        :code:`Filter`, :code:`Chain`, or :code:`Graph` object interpretation
        of :code:`filter_spec`. No copy is performed if the input is already a
        :code:`Graph` and :code:`copy=False`.

    If the input expression could not be parsed, :code:`FiltergraphInvalidExpression` will be raised.
    """

    if not filter_specs:
        return fgb.Chain()

    if isinstance(filter_specs, (fgb.Filter, fgb.Chain, fgb.Graph)):
        return type(filter_specs)(filter_specs) if copy else filter_specs

    try:
        specs, links, sws_flags = filter_utils.parse_graph(filter_specs, False)
    except Exception as e:
        raise FiltergraphInvalidExpression from e

    return (
        fgb.Graph(specs, links, sws_flags)
        if links or sws_flags or len(specs) > 1
        else fgb.Filter(specs[0][0])
        if len(specs[0]) == 1
        else fgb.Chain(specs[0])
    )


def as_filtergraph_object_like(
    filter_specs: str | FilterGraphObject,
    like: FilterGraphObject,
    copy: bool = False,
) -> FilterGraphObject:
    """Try to convert input filtergraph spec to match the type of like object

    :param filter_spec: filtergraph expression or object.
    :param like: reference filtergraph object to match the type
    :param copy: :code:`True` to copy if the input is a :code:`Chain` or a :code:`Graph`.
        :code:`Filter` objects are immutable so they are always returned as is.
    :return: Filtergraph object of the same type as :code:`like` object.
        No copy is performed if the input is already a :code:`Graph` and :code:`copy=False`.
    """
    otype = type(like)
    return (
        filter_specs
        if not copy and isinstance(filter_specs, otype)
        else otype(filter_specs)
    )


def atleast_filterchain(
    filter_specs: str | FilterGraphObject, copy: bool = False
) -> Chain | Graph:
    """Convert the input to a filter graph object

    :param filter_spec: filtergraph expression or object.
    :param copy: True to copy even if the input is a Filter object.
    :return: Depending on the complexity of the :code:`filter_spec`, :code:`Filter`,
             :code:`Chain`, or :code:`Graph` object interpretation of :code:`filter_spec`.
             No copy is performed if the input is already a :code:`Graph` and :code:`copy=False`.
    """

    if isinstance(filter_specs, (fgb.Chain, fgb.Graph)):
        return type(filter_specs)(filter_specs) if copy else filter_specs

    if isinstance(filter_specs, fgb.Filter):
        return fgb.Chain(filter_specs)

    # str input
    specs, links, sws_flags = filter_utils.parse_graph(filter_specs, False)
    return (
        fgb.Graph(specs, links, sws_flags)
        if links or sws_flags or len(specs) > 1
        else fgb.Chain(specs[0])
    )
