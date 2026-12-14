#
#   Copyright 2022 Hopsworks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#

"""How long a polling wait sleeps between two reads."""

from __future__ import annotations


def poll_interval(
    waited: float, shortest: float, longest: float, share: float = 0.1
) -> float:
    """The sleep before the next read of a wait that has lasted `waited` seconds.

    A wait sleeps `share` of the time it has already waited, between `shortest` and `longest`.
    What ends within seconds is seen within `shortest`, and a wait of minutes is read about as often as at a fixed `longest`.
    """
    return min(longest, max(shortest, waited * share))
