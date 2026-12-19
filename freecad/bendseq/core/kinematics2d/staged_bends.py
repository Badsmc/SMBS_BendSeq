"""Operation-level pre-bend and finish-bend sequencing.

A physical bend ID remains the single FoldState key. Operations have distinct IDs
but never create duplicate bend zones or geometry. Each operation sets a cumulative
absolute angle, not an additional angle to add.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Sequence

from .fold_sequence import (
    ANGLE_EPS, BendSequenceController, PlaybackStatus, SequenceError,
)


@dataclass(frozen=True)
class BendOperation:
    operation_id: str
    bend_id: str
    target_angle_deg: float
    kind: str = "SINGLE"  # SINGLE, PREBEND, FINISH

    def to_dict(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "bend_id": self.bend_id,
            "target_angle_deg": self.target_angle_deg,
            "kind": self.kind,
        }


class StagedBendSequenceController(BendSequenceController):
    """Playback over operation steps, with a single authoritative physical FoldState.

    The inherited 'order' remains the unique physical bend order for older
    FreeCAD data contracts. 'operation_steps' is the real simulation timeline.
    Physical validators must explicitly support repeated operations before they
    can claim to validate a staged plan.
    """

    def __init__(self, fold_state, order=None, speed_deg_per_sec=90.0):
        self._stage_steps = None
        self._completed_steps = 0
        super().__init__(fold_state, order=order, speed_deg_per_sec=speed_deg_per_sec)
        self._stage_steps = tuple(
            BendOperation(bid, bid, self.target_for(bid))
            for bid in self.order
        )

    @property
    def operation_steps(self) -> tuple[BendOperation, ...]:
        return self._stage_steps

    @property
    def has_stages(self) -> bool:
        return any(step.kind != "SINGLE" for step in self._stage_steps)

    @property
    def completed_step_count(self) -> int:
        return self._completed_steps

    @property
    def total_steps(self) -> int:
        return len(self._stage_steps) if self._stage_steps is not None else len(self.order)

    def operation_at(self, index: int) -> BendOperation:
        if not 0 <= index < self.total_steps:
            raise SequenceError("Operation index out of range")
        return self._stage_steps[index]

    @property
    def active_operation_id(self) -> str:
        return self.operation_at(self.active_index).operation_id

    @property
    def active_bend_id(self) -> str:
        if self._stage_steps is None:
            return super().active_bend_id
        return self.operation_at(self.active_index).bend_id

    @property
    def target_angle_deg(self) -> float:
        if self._stage_steps is None:
            return super().target_angle_deg
        return self.operation_at(self.active_index).target_angle_deg

    def operation_start_deg(self, index: int) -> float:
        step = self.operation_at(index)
        for prev in reversed(self._stage_steps[:index]):
            if prev.bend_id == step.bend_id:
                return prev.target_angle_deg
        return 0.0

    def _rebuild_single_steps(self) -> None:
        self._stage_steps = tuple(
            BendOperation(bid, bid, self.target_for(bid))
            for bid in self.order
        )
        self._completed_steps = 0

    def set_bend_order(self, order: Sequence[str]) -> None:
        if self._stage_steps is not None and self.has_stages:
            raise SequenceError(
                "For pre-bends, change the operation order instead of the original bend order."
            )
        super().set_bend_order(order)
        if self._stage_steps is not None:
            self._rebuild_single_steps()

    def move_up(self, index=None) -> int:
        if not self.has_stages:
            idx = super().move_up(index)
            self._rebuild_single_steps()
            return idx
        idx = self.active_index if index is None else int(index)
        if idx <= 0:
            return idx
        order = [s.operation_id for s in self._stage_steps]
        order[idx - 1], order[idx] = order[idx], order[idx - 1]
        self.reorder_operations(order)
        self.active_index = idx - 1
        return self.active_index

    def move_down(self, index=None) -> int:
        if not self.has_stages:
            idx = super().move_down(index)
            self._rebuild_single_steps()
            return idx
        idx = self.active_index if index is None else int(index)
        if idx >= self.total_steps - 1:
            return idx
        order = [s.operation_id for s in self._stage_steps]
        order[idx], order[idx + 1] = order[idx + 1], order[idx]
        self.reorder_operations(order)
        self.active_index = idx + 1
        return self.active_index

    def restore_canonical_order(self) -> None:
        if not self.has_stages:
            super().restore_canonical_order()
            self._rebuild_single_steps()
            return
        sorted_steps = sorted(
            self._stage_steps,
            key=lambda s: (
                self.canonical_order.index(s.bend_id),
                0 if s.kind == "PREBEND" else 1,
            ),
        )
        self.reorder_operations([s.operation_id for s in sorted_steps])
        self.active_index = 0

    def add_prebend(self, bend_id, intermediate_angle_deg, *, operation_id=None, append=False):
        """Edit an existing pass or insert a new pass immediately before FINISH.

        The original two-argument API still updates the first pre-bend.
        Targets are signed absolute angles, never angle increments.
        """
        self._ensure_can_reorder()
        if bend_id not in self.canonical_order:
            raise SequenceError("Unknown physical bend: " + bend_id)
        try:
            intermediate = float(intermediate_angle_deg)
        except (ValueError, TypeError) as exc:
            raise SequenceError("Enter a numeric intermediate angle.") from exc
        steps = list(self.operation_steps)
        indices = [i for i, op in enumerate(steps) if op.bend_id == bend_id]
        if operation_id is not None:
            index = next((i for i in indices[:-1] if steps[i].operation_id == operation_id), None)
            if index is None or append:
                raise SequenceError("Unknown pre-bend operation.")
        else:
            index = indices[-1] if append else indices[0]
        if index == indices[-1]:
            steps[index] = BendOperation(f"{bend_id}.{len(indices)+1}", bend_id,
                                         self.target_for(bend_id), "FINISH")
            steps.insert(index, BendOperation(f"{bend_id}.{len(indices)}", bend_id,
                                              intermediate, "PREBEND"))
        else:
            steps[index] = BendOperation(steps[index].operation_id, bend_id, intermediate, "PREBEND")
        self._validate_timeline(steps)
        self._stage_steps = tuple(steps)
        self.active_index = index
        self._completed_steps = 0
        self.status = PlaybackStatus.IDLE

    def remove_prebend(self, bend_id, *, operation_id=None):
        """Remove one selected pass, or collapse the entire split for legacy callers."""
        self._ensure_can_reorder()
        steps = [op for op in self.operation_steps if not (
            op.bend_id == bend_id and op.kind == "PREBEND"
            and (operation_id is None or op.operation_id == operation_id))]
        if len(steps) == self.total_steps:
            return
        indices = [i for i, op in enumerate(steps) if op.bend_id == bend_id]
        for number, index in enumerate(indices, 1):
            op = steps[index]
            steps[index] = (BendOperation(bend_id, bend_id, op.target_angle_deg)
                            if len(indices) == 1 else
                            BendOperation(f"{bend_id}.{number}", bend_id, op.target_angle_deg, op.kind))
        self._validate_timeline(steps)
        self._stage_steps = tuple(steps)
        if not self.has_stages:
            self.order = tuple(op.bend_id for op in self._stage_steps)
        self.active_index = indices[-1]
        self._completed_steps = 0
        self.status = PlaybackStatus.IDLE

    def _validate_timeline(self, steps):
        """Enforce one terminal pass and strictly increasing magnitude per line."""
        counts, previous, finished = {}, {}, set()
        for op in steps:
            bid = op.bend_id
            if bid in finished:
                raise SequenceError("Each bend must have exactly one final stage.")
            n = counts[bid] = counts.get(bid, 0) + 1
            target, final = op.target_angle_deg, self.target_for(bid)
            if op.kind == "PREBEND":
                if (not isfinite(target) or target * final <= 0
                        or not previous.get(bid, 0.) + ANGLE_EPS < abs(target) < abs(final)-ANGLE_EPS):
                    raise SequenceError("The intermediate angle must have the same sign as the final angle "
                                        "and lie strictly between 0° and the specified final angle.")
                previous[bid] = abs(target)
            else:
                if (op.kind == "SINGLE") != (n == 1):
                    raise SequenceError("Finish bend precedes pre-bend.")
                finished.add(bid)
            expected = bid if op.kind == "SINGLE" else f"{bid}.{n}"
            if op.operation_id != expected:
                raise SequenceError("Operation identity mismatch.")
        if finished != set(self.canonical_order) or len({op.operation_id for op in steps}) != len(steps):
            raise SequenceError("Each bend must have exactly one final stage.")

    def reorder_operations(self, operation_ids: Sequence[str]) -> None:
        self._ensure_can_reorder()
        ids = tuple(operation_ids)
        by_id = {step.operation_id: step for step in self._stage_steps}
        if (len(ids) != len(by_id) or len(set(ids)) != len(ids)
                or set(ids) != set(by_id)):
            raise SequenceError("The operation order contains missing or duplicate entries.")
        steps = tuple(by_id[op_id] for op_id in ids)
        self._validate_timeline(steps)
        active_id = self.active_operation_id
        self._stage_steps = steps
        if not self.has_stages:
            self.order = tuple(op.bend_id for op in self._stage_steps)
        self.active_index = ids.index(active_id)
        self._completed_steps = 0
        self.status = PlaybackStatus.IDLE

    def operation_snapshot(self) -> list[dict]:
        return [step.to_dict() for step in self._stage_steps]

    def restore_operation_snapshot(self, data: Sequence[dict]) -> None:
        self._ensure_can_reorder()
        if not isinstance(data, (list, tuple)):
            raise SequenceError("Invalid pre-bend operation list.")
        staged = []
        for entry in data:
            if not isinstance(entry, dict):
                raise SequenceError("Invalid operation.")
            bid = entry.get("bend_id")
            kind = entry.get("kind")
            op_id = entry.get("operation_id")
            if bid not in self.canonical_order or kind not in ("SINGLE", "PREBEND", "FINISH"):
                raise SequenceError("Unknown bend or operation stage.")
            target = entry.get("target_angle_deg")
            if isinstance(target, bool) or not isinstance(target, (int, float)) or not isfinite(target):
                raise SequenceError("Invalid stage angle.")
            final = self.target_for(bid)
            if kind in ("SINGLE", "FINISH") and abs(target - final) > ANGLE_EPS:
                raise SequenceError("Final angle differs from the model.")
            staged.append(BendOperation(op_id, bid, float(target), kind))
        self._validate_timeline(staged)
        self._stage_steps = tuple(staged)
        if not self.has_stages:
            self.order = tuple(op.bend_id for op in self._stage_steps)
        self.active_index = 0
        self._completed_steps = 0
        self.status = PlaybackStatus.IDLE

    def _state_for_prefix(self, count: int) -> dict[str, float]:
        angles = {bid: 0.0 for bid in self.canonical_order}
        for step in self._stage_steps[:count]:
            angles[step.bend_id] = step.target_angle_deg
        return angles

    def _sync_status_when_stopped(self) -> None:
        if self._stage_steps is None or not self.has_stages:
            return super()._sync_status_when_stopped()
        if self._completed_steps >= self.total_steps:
            self.status = PlaybackStatus.COMPLETED
        elif self._completed_steps == 0 and all(
            abs(a) < ANGLE_EPS for a in self.fold_state.angles.values()
        ):
            self.status = PlaybackStatus.IDLE
        else:
            self.status = PlaybackStatus.PAUSED

    def reset(self) -> None:
        super().reset()
        self._completed_steps = 0

    def is_valid_sequential_prefix(self) -> tuple[bool, int]:
        if not self.has_stages:
            return super().is_valid_sequential_prefix()
        count = self._completed_steps
        expected = self._state_for_prefix(count)
        active = self._stage_steps[count] if count < self.total_steps else None
        for bid, expected_angle in expected.items():
            actual = self.fold_state.angles[bid]
            if active is not None and active.bend_id == bid:
                lo = min(expected_angle, active.target_angle_deg)
                hi = max(expected_angle, active.target_angle_deg)
                if not lo - ANGLE_EPS <= actual <= hi + ANGLE_EPS:
                    return False, count
            elif abs(actual - expected_angle) > ANGLE_EPS:
                return False, count
        return True, min(count, self.total_steps - 1)

    def set_manual_angle(self, signed_angle_deg: float) -> None:
        if not self.has_stages:
            return super().set_manual_angle(signed_angle_deg)
        if self.active_index != self._completed_steps:
            raise SequenceError(
                "Select the next stage or press Reset before changing the angle."
            )
        angle = float(signed_angle_deg)
        start = self.operation_start_deg(self.active_index)
        end = self.target_angle_deg
        if not isfinite(angle) or not min(start, end) - ANGLE_EPS <= angle <= max(start, end) + ANGLE_EPS:
            raise SequenceError("Angle is outside the selected stage range.")
        if self.status == PlaybackStatus.PLAYING:
            self.status = PlaybackStatus.PAUSED
        self.fold_state.set_angle(self.active_bend_id, angle)
        self._sync_status_when_stopped()

    def play_all(self) -> None:
        if not self.has_stages:
            return super().play_all()
        if self.status == PlaybackStatus.PLAYING:
            return
        if self.status == PlaybackStatus.COMPLETED:
            self.reset()
        valid, _ = self.is_valid_sequential_prefix()
        if not valid:
            raise SequenceError("Angle order is invalid. Press Reset.")
        self.active_index = min(self._completed_steps, self.total_steps - 1)
        self.status = PlaybackStatus.PLAYING

    def mark_operation_completed(self) -> None:
        """Called by the machine cycle AFTER finishing its retract for this step."""
        if not self.has_stages:
            return
        if self._completed_steps >= self.total_steps:
            return
        step = self._stage_steps[self._completed_steps]
        if abs(self.fold_state.angles[step.bend_id] - step.target_angle_deg) > ANGLE_EPS:
            raise SequenceError("Actual angle has not reached the stage target.")
        self._completed_steps += 1
        if self._completed_steps == self.total_steps:
            self.status = PlaybackStatus.COMPLETED

    def advance_time(self, dt_sec: float) -> bool:
        if not self.has_stages:
            return super().advance_time(dt_sec)
        if self.status != PlaybackStatus.PLAYING or not isfinite(dt_sec) or dt_sec <= 0:
            return False
        if self._completed_steps >= self.total_steps:
            self.status = PlaybackStatus.COMPLETED
            return False
        self.active_index = self._completed_steps
        op = self._stage_steps[self.active_index]
        current = self.fold_state.angles[op.bend_id]
        diff = op.target_angle_deg - current
        rate = self.speed_deg_per_sec * min(float(dt_sec), 0.1)
        if abs(diff) <= rate + ANGLE_EPS:
            self.fold_state.set_angle(op.bend_id, op.target_angle_deg)
            self.mark_operation_completed()
            self.active_index = min(self._completed_steps, self.total_steps - 1)
        else:
            self.fold_state.set_angle(op.bend_id, current + (rate if diff > 0 else -rate))
        return True

    def next_step(self) -> None:
        if not self.has_stages:
            return super().next_step()
        if self.status == PlaybackStatus.PLAYING:
            self.pause()
        valid, _ = self.is_valid_sequential_prefix()
        if not valid:
            raise SequenceError("Stage order is invalid. Press Reset.")
        if self._completed_steps < self.total_steps:
            op = self._stage_steps[self._completed_steps]
            self.fold_state.set_angle(op.bend_id, op.target_angle_deg)
            self.mark_operation_completed()
        self.active_index = min(self._completed_steps, self.total_steps - 1)
        self._sync_status_when_stopped()

    def seek_staged_operation_start(self, index: int) -> None:
        """Restore the start of a single, pre-bend or finish operation."""
        self.operation_at(index)
        self.fold_state.restore_angles(self._state_for_prefix(index))
        self._completed_steps = self.active_index = index
        self._sync_status_when_stopped()

    def previous_step(self) -> None:
        if not self.has_stages:
            return super().previous_step()
        if self.status == PlaybackStatus.PLAYING:
            self.pause()
        valid, _ = self.is_valid_sequential_prefix()
        if not valid:
            raise SequenceError("Stage order is invalid. Press Reset.")
        if self._completed_steps < self.total_steps:
            current = self._stage_steps[self._completed_steps]
            start = self.operation_start_deg(self._completed_steps)
            if abs(self.fold_state.angles[current.bend_id] - start) > ANGLE_EPS:
                self.fold_state.set_angle(current.bend_id, start)
                self.active_index = self._completed_steps
                self._sync_status_when_stopped()
                return
        self.seek_staged_operation_start(max(0, self._completed_steps - 1))

    def status_line(self) -> str:
        if not self.has_stages:
            return super().status_line()
        step = self.operation_at(self.active_index)
        return (
            f"Stage {self.active_index+1}/{self.total_steps} | "
            f"{step.operation_id} ({step.kind}) | "
            f"{self.current_angle_deg:+.1f}° / {step.target_angle_deg:+.1f}° | "
            f"{self.status.value}"
        )

