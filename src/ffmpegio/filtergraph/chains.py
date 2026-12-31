from __future__ import annotations

from collections import UserList
from collections.abc import Callable, Generator, Iterable, Sequence
from typing import Literal
from typing import TYPE_CHECKING

from .. import filtergraph as fgb
from .._typing import Iterable
from . import abc
from . import utils as filter_utils
from .convert import as_filter, as_filterchain, as_filtergraph
from .exceptions import (
    FFmpegioError,
    FiltergraphConversionError,
    FiltergraphInvalidExpression,
    FiltergraphInvalidIndex,
)
if TYPE_CHECKING:
    from .filters import Filter
    from .graphs import Graph
    from .typing import PAD_INDEX

__all__ = ["Chain"]


class Chain(abc.FilterGraphObject, UserList):
    """List of FFmpeg filters, connected in series

    Chain() to instantiate empty Graph object

    Chain(obj) to copy-instantiate Graph object from another

    Chain('...') to parse an FFmpeg filtergraph expression

    :param filter_specs: single-in-single-out filtergraph description without
        labels, defaults to :code:`None`
    """

    class Error(FFmpegioError):
        pass

    def __init__(
        self,
        filter_specs: str | abc.FilterGraphObject | Iterable[str | Filter] = None,
    ):
        """FFmpeg filterchain

        :param filter_specs: filtergraph specification, defaults to create an
            empty graph. Acceptable formats include:

            * :code:`str` of a single-chain FFmpeg filtergraph expression without
                any labels or the :code:`'[sws_flags=flags;]'` clause.
            * :py:class:`Chain` object to copy-construct
            * :py:class:`Filter` object to create a single-filter chain
            * :py:class:`Graph` object with only one chain without any labels or
                :code:`sws_flags`
            * An iterable of :py:class:`Filter` constructor arguments
        """

        if isinstance(filter_specs, str):
            filter_specs, links, sws_flags = filter_utils.parse_graph(
                filter_specs, False
            )
            if links:
                raise FiltergraphInvalidExpression(
                    "filter_specs with link labels cannot be represented by the Chain class. Use Graph instead."
                )
            if sws_flags:
                raise FiltergraphInvalidExpression(
                    "filter_specs with sws_flags cannot be represented by the Chain class. Use Graph instead."
                )
            if len(filter_specs) != 1:
                raise FiltergraphInvalidExpression(
                    "filter_specs str must resolve to a single-chain filtergraph. Use Graph instead."
                )
            filter_specs = filter_specs[0]
        elif isinstance(filter_specs, fgb.Graph):
            if not filter_specs.is_simple_chain():
                raise FiltergraphConversionError(
                    "Cannot convert only a 'simple-chain' `Graph` object can be converted to a `Chain` object"
                )
            filter_specs = filter_specs[0] if len(filter_specs) > 0 else []
        elif isinstance(filter_specs, fgb.Filter):
            filter_specs = [filter_specs]
        elif filter_specs is None:
            filter_specs = []

        super().__init__([as_filter(spec) for spec in filter_specs])

    # def __eq__(self, value: FilterGraphObject | str) -> bool:
    def __eq__(self, value: object) -> bool:
        try:
            return UserList.__eq__(self, as_filterchain(value))
        except FiltergraphConversionError:
            return False

    # def __ne__(self, value: FilterGraphObject | str) -> bool:
    def __ne__(self, value: object) -> bool:
        try:
            return UserList.__ne__(self, as_filterchain(value))
        except FiltergraphConversionError:
            return True

    def copy(self) -> Chain:
        return Chain(self)

    def compose(
        self,
        show_unconnected_inputs: bool = False,
        show_unconnected_outputs: bool = False,
    ):

        return (
            fgb.Graph([self.data]).compose(
                show_unconnected_inputs, show_unconnected_outputs
            )
            if show_unconnected_inputs or show_unconnected_outputs
            else filter_utils.compose_graph([self.data])
        )

    def __repr__(self):
        type_ = type(self)
        return f"""<{type_.__module__}.{type_.__qualname__} object at {hex(id(self))}>
    FFmpeg expression: \"{self.compose(True, True)}\"
    Number of filters: {len(self.data)}
    Input pads ({self.get_num_inputs()}): {", ".join((str(id) for id, *_ in self.iter_input_pads()))}
    Output pads: ({self.get_num_outputs()}): {", ".join((str(id) for id, *_ in self.iter_output_pads()))}
"""

    def __getitem__(self, key: int | slice | tuple[int | slice, int | slice]) -> Filter:
        if not isinstance(key, (int, slice)):
            i, key = key
            if i != 0:
                raise IndexError("Invalid chain index")

        return UserList.__getitem__(self, key)

    def __setitem__(self, key, value):
        UserList.__setitem__(self, key, as_filter(value))

    def get_num_chains(self) -> int:
        return 1

    def get_num_filters(self, chain: int | None = None) -> int:
        """get the number of filters of the specfied chain

        :param chain: id of the chain, defaults to :code:`None`  to get the total number
                      of filters across all chains
        """

        if chain:
            raise ValueError(f"{chain=} is invalid. Filter object only has 1 chain.")
        return len(self)

    def get_num_inputs(self, exclude_stream_specs: bool | None = None) -> int:
        return len(list(self.iter_input_pads()))

    def get_num_outputs(self) -> int:
        return len(list(self.iter_output_pads()))

    def is_last_filter(self, filter_id: int) -> bool:
        """Returns True if the given id is the last filter of the chain"""
        return filter_id == len(self) - 1

    def normalize_pad_index(
        self, input: bool, index: PAD_INDEX
    ) -> tuple[int, int, int]:
        """normalize pad index.

        Returns three-element pad index with non-negative indices.

        :param input: True to check the input pad index, False the output.
        :param index: pad index to be normalized
        :type index: PAD_INDEX
        :return: normalized pad index
        """

        if isinstance(index, int):
            index = (0, 0, index)
        elif len(index) == 1:
            index = (0, 0, *index)
        else:
            if len(index) == 2:
                index = (0, *index)
            if index[-2] < 0:
                index = (index[-3], len(self) + index[-2], index[-1])

        return self[index[1]].normalize_pad_index(input, index)

    def add_label(
        self,
        label: str,
        inpad: PAD_INDEX | None = None,
        outpad: PAD_INDEX | None = None,
        force: bool = False,
    ) -> Graph:
        """label a filter pad

        :param label: name of the new label. Square brackets are optional.
        :param inpad: input filter pad index or a sequence of pads, defaults to :code:`None`
        :type inpad: PAD_INDEX | None
        :param outpad: output filter pad index, defaults to :code:`None`
        :type outpad: PAD_INDEX | None
        :param force: True to delete existing labels, defaults to :code:`None`
        :return: actual label name

        Only one of inpad and outpad argument must be given.

        If given label already exists, no new label will be created.

        If label has a trailing number, the number will be dropped and replaced with an
        internally assigned label number.

        """

        # must convert to FilterGraph as it's the only object with labels
        fg = fgb.Graph([self])
        return fg.add_label(label, inpad, outpad, force)

    def append(self, item):
        return UserList.append(self, as_filter(item))

    def extend(self, other: Chain | Sequence[Filter | str]):
        return UserList.extend(self, [as_filter(f) for f in other])

    def insert(self, i, item):
        return UserList.insert(self, i, as_filter(item))

    def __contains__(self, item):
        item = as_filter(item)
        return any(f == item for f in self.data)

    def __ior__(self, other):
        raise Chain.Error("cannot assign operation outcome which is not a filterchain")

    def __iadd__(self, other):
        if len(other):
            fg = self + other if len(self) else Chain(other)

            if isinstance(fg, fgb.Graph):
                raise Chain.Error(
                    "cannot assign operation outcome which is not a filterchain"
                )
            self.data = fg.data
        return self

    def __irshift__(self, other):
        if len(other):
            fg = self >> other if len(self) else Chain(other)

            if isinstance(fg, fgb.Graph):
                raise Chain.Error(
                    "cannot assign operation outcome which is not a filterchain"
                )
            self.data = fg.data
            return self

    def iter_chains(self) -> Iterator[Chain]:
        """iterate over chains of the filtergraphobject

        :yields: chain object
        """

        if len(self):
            yield self

    def _iter_pads(
        self,
        iter_filter_pad: Callable,
        filter_nochain: int,
        pad: int | None,
        filter: int | None,
        chain: Literal[0] | None,
        exclude_chainable: bool,
        chainable_first: bool,
        include_connected: bool,
        chainable_only: bool,
    ) -> Iterator[tuple[PAD_INDEX, Filter, bool]]:
        """Iterate over input pads of the filters on the filterchain

        :param filters: list of filters to iterate
        :param iter_filter_pad: :py:class:`Filter` class function to iterate on filter pads
        :param filter_nochain: index of the filter, which pads are not chained
            (i.e., implicitly connected)
        :param pad: pad id
        :param filter: filter index
        :param chain: chain index
        :param exclude_chainable: True to leave out the last pads
        :param chainable_first: True to yield the last pad first then the rest
        :param include_connected: True to include pads connected to input
            streams, defaults to False
        :yield: filter pad index, filter object, and True if no connection
        :ytype: tuple[PAD_INDEX, Filter, bool]
        """

        if len(self) == 0:
            return

        if isinstance(chain, int) and chain != 0:
            # Filterchain has only one chain.
            raise FiltergraphInvalidIndex(f"Invalid {chain=} id")

        if chainable_only:
            if filter is not None:
                if filter < 0:
                    filter = len(self) + filter
                if filter != filter_nochain:
                    raise FiltergraphInvalidIndex(
                        f"{filter=} id is not chainable filter."
                    )
            filters = [self.data[filter_nochain]]
            i_first = filter_nochain

        elif filter is None:
            # iterate over all filters
            filters = self.data
            i_first = 0
        else:
            try:
                filters = [self.data[filter]]
            except IndexError:
                raise FiltergraphInvalidIndex(f"Invalid {filter=} id.")
            i_first = filter

        # iterate over all filters
        for i, f in enumerate(filters):
            fid = i_first + i
            no_chainables = (
                (not include_connected and fid != filter_nochain)  # chained filter
                or (exclude_chainable and fid == filter_nochain)
            )
            try:
                for pidx, filter_obj, other_pidx in iter_filter_pad(
                    f,
                    pad,
                    exclude_chainable=no_chainables,
                    chainable_first=chainable_first,
                    chainable_only=chainable_only,
                ):
                    yield (fid, *pidx), filter_obj, other_pidx
            except FiltergraphInvalidIndex:
                pass

    def iter_input_pads(
        self,
        pad: int | None = None,
        filter: int | None = None,
        chain: Literal[0] | None = None,
        *,
        exclude_stream_specs: bool | None = False,
        only_stream_specs: bool = False,
        exclude_chainable: bool = False,
        chainable_first: bool = False,
        include_connected: bool = False,
        unlabeled_only: bool = False,
        chainable_only: bool = False,
        full_pad_index: bool = False,
    ) -> Iterator[tuple[PAD_INDEX, Filter, PAD_INDEX | None]]:

        for index, filter_obj, other_index in self._iter_pads(
            fgb.Filter.iter_input_pads,
            0,
            pad,
            filter,
            chain,
            exclude_chainable,
            chainable_first,
            include_connected,
            chainable_only,
        ):
            if other_index is None:
                out_index = None
            else:
                # get the last output pad of the previous filter
                out_i = index[1] - 1
                out_index = (0, out_i, self[out_i].get_num_outputs() - 1)

            yield (
                ((0, *index), filter_obj, out_index)
                if full_pad_index
                else (index, filter_obj, out_index)
            )

    def iter_output_pads(
        self,
        pad: int | None = None,
        filter: int | None = None,
        chain: int | None = None,
        *,
        exclude_chainable: bool = False,
        chainable_first: bool = False,
        include_connected: bool = False,
        unlabeled_only: bool = False,
        chainable_only: bool = False,
        full_pad_index: bool = False,
    ) -> Iterator[tuple[PAD_INDEX, Filter, PAD_INDEX | None]]:

        for index, filter_obj, other_index in self._iter_pads(
            fgb.Filter.iter_output_pads,
            len(self.data) - 1,
            pad,
            filter,
            chain,
            exclude_chainable,
            chainable_first,
            include_connected,
            chainable_only,
        ):
            if other_index is None:
                in_index = None
            else:
                # get the last input pad of the next filter
                in_i = index[1] + 1
                in_index = (0, in_i, self[in_i].get_num_inputs() - 1)
            yield (
                ((0, *index), filter_obj, in_index)
                if full_pad_index
                else (index, filter_obj, in_index)
            )

    def connect(
        self,
        right: abc.FilterGraphObject,
        from_left: PAD_INDEX | str | list[PAD_INDEX | str],
        to_right: PAD_INDEX | str | list[PAD_INDEX | str],
        *,
        from_right: PAD_INDEX | str | list[PAD_INDEX | str] | None = None,
        to_left: PAD_INDEX | str | list[PAD_INDEX | str] | None = None,
        chain_siso: bool = True,
        sws_flags_policy: Literal["first", "last"] | int | None = None,
        inplace: bool = False,
    ) -> Graph | Chain | None:

        return self._connect(
            fgb.Graph.connect,
            right,
            from_left,
            to_right,
            from_right,
            to_left,
            chain_siso,
            sws_flags_policy,
            inplace,
        )

    def rconnect(
        self,
        left: abc.FilterGraphObject,
        from_left: PAD_INDEX | str | list[PAD_INDEX | str],
        to_right: PAD_INDEX | str | list[PAD_INDEX | str],
        *,
        from_right: PAD_INDEX | str | list[PAD_INDEX | str] | None = None,
        to_left: PAD_INDEX | str | list[PAD_INDEX | str] | None = None,
        chain_siso: bool = True,
        sws_flags_policy: Literal["first", "last"] | int | None = None,
    ) -> Graph | Chain | None:

        return self._connect(
            fgb.Graph.rconnect,
            left,
            from_left,
            to_right,
            from_right,
            to_left,
            chain_siso,
            sws_flags_policy,
        )

    def _connect(
        self,
        graph_connect,  # Graph.connect or Graph.rconnect
        other: abc.FilterGraphObject,
        from_left: PAD_INDEX | str | list[PAD_INDEX | str],
        to_right: PAD_INDEX | str | list[PAD_INDEX | str],
        from_right: PAD_INDEX | str | list[PAD_INDEX | str] | None,
        to_left: PAD_INDEX | str | list[PAD_INDEX | str] | None,
        chain_siso: bool,
        sws_flags_policy: Literal["first", "last"] | int | None,
        inplace: bool,
    ) -> Graph | Chain | None:
        """helper for connect and rconnect"""

        fg = graph_connect(
            fgb.Graph(self),
            other,
            from_left,
            to_right,
            from_right=from_right,
            to_left=to_left,
            chain_siso=chain_siso,
            sws_flags_policy=sws_flags_policy,
            inplace=False,
        )

        return self._convert_graph(inplace, fg)

    def _convert_graph(self, inplace, fg):
        if not inplace:
            return fg[0] if fg.is_simple_chain() else fg

        if isinstance(fg, Chain):
            self.clear()
            self.extend(fg)
        elif fg.is_simple_chain():
            self.clear()
            if len(fg):
                self.extend(fg[0])
        else:
            raise ValueError(
                "'inplace=True' but resulting filtergraph is not a simple chain."
            )

    def attach(
        self,
        right: abc.FilterGraphObject | str | list[str | tuple[str, PAD_INDEX]],
        left_on: PAD_INDEX | str | list[PAD_INDEX | str | None] | None = None,
        right_on: PAD_INDEX | str | list[PAD_INDEX | str | None] | None = None,
        *,
        chainable_only: bool | Literal["left", "right", "auto"] = "auto",
        chain_siso: bool = True,
        inplace: bool = False,
    ) -> Chain | Graph:

        if chainable_only == "auto":
            chainable_only = True

        try:
            assert left_on is None and right_on is None and chainable_only is True
            right_obj = as_filterchain(right)
        except (AssertionError, FiltergraphInvalidExpression):
            return self._convert_graph(
                inplace,
                as_filtergraph(self).attach(
                    right,
                    left_on,
                    right_on,
                    chainable_only=chainable_only,
                    chain_siso=chain_siso,
                    inplace=False,
                ),
            )

        left_pad = next(self.iter_output_pads(chainable_only=True))[0]
        right_pad = next(right_obj.iter_input_pads(chainable_only=True))[0]
        return self.connect(
            right_obj, left_pad, right_pad, chain_siso=chain_siso, inplace=inplace
        )

    def rattach(
        self,
        left: abc.FilterGraphObject | str | list[str | tuple[str, PAD_INDEX]],
        left_on: PAD_INDEX | str | list[PAD_INDEX | str | None] | None = None,
        right_on: PAD_INDEX | str | list[PAD_INDEX | str | None] | None = None,
        *,
        chainable_only: bool | Literal["left", "right", "auto"] = "auto",
        chain_siso: bool = True,
    ) -> Chain | Graph:

        if chainable_only == "auto":
            chainable_only = True

        try:
            assert left_on is None and right_on is None and chainable_only is True
            left_obj = as_filterchain(left)
        except (AssertionError, FiltergraphInvalidExpression):
            return self._convert_graph(
                False,
                as_filtergraph(self).rattach(
                    left,
                    left_on,
                    right_on,
                    chainable_only=chainable_only,
                    chain_siso=chain_siso,
                ),
            )

        left_pad = next(left_obj.iter_output_pads(chainable_only=True))[0]
        right_pad = next(self.iter_input_pads(chainable_only=True))[0]
        return left_obj.connect(
            self, left_pad, right_pad, chain_siso=chain_siso, inplace=False
        )

    def _input_pad_is_available(self, index: tuple[int, int, int]) -> bool:
        """returns True if specified input pad index is available"""

        pos = index[1]
        if pos < 0 or pos >= len(self):
            return False

        # if chained to the previous filter, not avail
        pad_pos = index[2]
        n = self[pos].get_num_inputs()
        return pad_pos >= 0 and pad_pos < (n - 1 if pos else n)

    def _output_pad_is_available(self, index: tuple[int, int, int]) -> bool:
        """returns True if specified output pad index is available"""

        pos = index[1]
        nchain = len(self)
        if pos < 0 or pos >= nchain:
            return False

        # if chained to the next filter, not avail
        pad_pos = index[2]
        n = self[pos].get_num_outputs()
        return pad_pos >= 0 and pad_pos < (n - 1 if pos < nchain - 1 else n)

    def _check_partial_pad_index(
        self, index: tuple[int | None, int | None, int | None], is_input: bool
    ) -> bool:
        """:code:`True` if defined values of the partial pad index are valid"""

        if index[0] is not None and index[0] > 0:
            return False

        filter = index[1]
        if filter is not None and (filter < 0 or filter >= len(self)):
            return False

        return any(
            f._check_partial_pad_index((None, None, index[2]), is_input) for f in self
        )

    def _input_pad_is_chainable(self, index: tuple[int, int, int]) -> bool:
        """:code:`True` if specified input pad is chainable"""
        if index[0]:
            return False
        try:
            filter = self[index[1]]
        except IndexError:
            return False
        else:
            return filter._input_pad_is_chainable((0, 0, index[2]))

    def _output_pad_is_chainable(self, index: tuple[int, int, int]) -> bool:
        """:code:`True` if specified output pad is chainable"""
        if index[0]:
            return False
        try:
            filter = self[index[1]]
        except IndexError:
            return False
        else:
            return filter._output_pad_is_chainable((0, 0, index[2]))
