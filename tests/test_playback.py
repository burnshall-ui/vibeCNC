"""Playback behaviour without Qt, timers or rendering."""
import unittest
from dataclasses import replace

from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Move, ToolChange, Toolpath
from vibe_cnc.playback import PlaybackController, PlaybackIndex, ToolChangeIndex


class ToolChangeIndexTests(unittest.TestCase):
    def test_empty_program_has_no_active_tool(self):
        self.assertEqual(ToolChangeIndex(Toolpath()).at(10), 0)

    def test_change_is_effective_on_its_line_in_either_seek_direction(self):
        path = Toolpath(tool_changes=(ToolChange(12, 1, (0., 0.)),
                                      ToolChange(3, 5, (0., 0.))))
        tools = PlaybackIndex(path).tools
        self.assertIsNone(tools.change_at(2))
        self.assertEqual(tools.change_at(4), path.tool_changes[1])
        self.assertEqual([tools.at(line) for line in (1, 3, 11, 12, 25, 4, 0)],
                         [0, 5, 5, 1, 1, 5, 0])


def parse(code):
    return GCodeParser(chuck_z=-1000., tools={}).analyze(code)


class PlaybackControllerTests(unittest.TestCase):
    def setUp(self):
        self.player = PlaybackController()

    def run_program(self, code):
        self.player.load(parse(code))
        self.player.start()
        return self.player

    def cycle(self, moves=5):
        """A known number of moves in a block with its own optional stop."""
        analysis = parse("G00 X40. Z0.\nG01 Z-5. M01\nG00 X60.\nM30")
        first, _, last = analysis.toolpath.moves
        passes = tuple(Move(2, (40., -i), (40., -i - 1), 'cut') for i in range(moves))
        path = Toolpath(moves=(first, *passes, last))
        self.player.load(replace(analysis, toolpath=path))
        return self.player

    def test_incomplete_program_stops_at_boundary_even_after_seek(self):
        player = self.run_program("G00 X40 Z2\nG71 U1\nG71 P10 Q20\nN10 G00 X30\nG20\nN20 G01 Z-10")
        self.assertEqual(player.step().line, 1)
        player.seek(1)
        self.assertEqual(player.step().line, 2)
        self.assertEqual(player.step().reason, "incomplete")
        self.assertEqual(player.state, "STOPPED")
        self.assertIsNone(player.step())
        self.assertEqual(self.run_program("G65 P42").step().reason, "incomplete")

    def test_feed_hold_resume_reset_and_reload(self):
        p = self.run_program("G00 X30.\nG01 Z-10.")
        self.assertEqual(p.step().line, 1)
        p.pause()
        self.assertIsNone(p.step())
        self.assertEqual((p.state, p.shown_line), ('PAUSED', 1))
        p.start()
        self.assertEqual(p.step().line, 2)
        p.reset()
        self.assertIsNone(p.step())
        self.assertEqual((p.current_line, p.move, p.shown_line), (0, 0, 0))
        p.start()
        self.assertEqual(p.step().line, 1)
        p.load(parse("M30"))
        self.assertEqual((p.state, p.current_line), ('STOPPED', 0))

    def test_only_parsed_stops_interrupt_and_end_wins(self):
        for end in ('M02', 'M30', 'M99'):
            with self.subTest(end=end):
                p = self.run_program(f"(M00)\nM01\nM00\nM01\nM00 {end}\nG00 X20.")
                self.assertIsNone(p.step(optional_stop=True).reason)
                self.assertIsNone(p.step().reason)
                self.assertEqual(p.step().reason, 'pause')
                self.assertEqual(p.state, 'PAUSED')
                p.start()
                self.assertEqual(p.step(optional_stop=True).reason, 'optional')
                self.assertEqual(p.state, 'PAUSED')
                p.start()
                frame = p.step(single_block=True)
                self.assertEqual((frame.reason, frame.code), ('end', end))
                self.assertEqual((p.state, p.current_line), ('STOPPED', 0))
                self.assertIsNone(p.step())

    def test_empty_and_motionless_programs_still_have_editor_rows(self):
        for source in ('', 'G18\n', '(note)\nM05'):
            with self.subTest(source=source):
                p = self.run_program(source)
                self.assertIsNone(p.seek(10))
                for line in range(1, source.count('\n') + 2):
                    self.assertEqual(p.step().line, line)
                self.assertEqual(p.step().reason, 'eof')
                self.assertEqual(p.state, 'STOPPED')
                self.assertIsNone(p.seek(0))
                self.assertEqual(p.state, 'STOPPED')

    def test_single_block_treats_the_entire_cycle_as_one_line(self):
        p = self.cycle()
        p.start()
        frame = p.step(single_block=True)
        self.assertEqual((frame.reason, frame.interval_ms, frame.glide_ms), ('single', 500, 450))
        p.start()
        frame = p.step(single_block=True)
        self.assertEqual((frame.line, frame.step, frame.reason), (2, None, 'single'))
        self.assertEqual((p.state, p.current_line, p.move), ('PAUSED', 2, 0))
        p.start()
        self.assertEqual(p.step().line, 3)

    def test_single_block_goes_past_rows_without_code(self):
        # Five presses on the heading looked as if the key did nothing.
        p = self.run_program("%\n(SHAFT)\n\n(STOCK D40 L50) \nN10 G21\n(NOTE)\nG00 X40. Z2. (GO)\nM30\n%")
        stops = []
        while p.state != 'STOPPED':
            stops.append(p.step(single_block=True).line)
            if p.state == 'PAUSED':
                p.start()
        self.assertEqual(stops, [5, 7, 8])
        # Running through, the highlight still passes over every row.
        p.start()
        self.assertEqual([p.step().line for _ in range(5)], [1, 2, 3, 4, 5])
        # Nothing but comments: it ends instead of stopping at each.
        p = self.run_program("(A)\n(B)")
        self.assertEqual(p.step(single_block=True).reason, 'eof')

    def test_cycle_stop_is_checked_only_after_the_last_move(self):
        p = self.cycle()
        self.assertEqual(p.index.weights(), [1.] + [0.4] * 5 + [1.])
        p.start()
        p.step()
        for step in range(1, 5):
            frame = p.step(optional_stop=True)
            self.assertEqual((frame.line, frame.step, frame.reason), (2, step, None))
            self.assertEqual((frame.interval_ms, frame.glide_ms), (80, 72))
        last = p.step(optional_stop=True)
        self.assertEqual((last.step, last.reason, last.code), (5, 'optional', 'M01'))
        self.assertEqual((p.state, p.move), ('PAUSED', 0))

    def test_long_cycle_reaches_its_last_move_in_at_most_eighty_ticks(self):
        p = self.cycle(1001)
        p.start()
        p.step()
        steps = []
        for _ in range(80):
            frame = p.step()
            steps.append(frame.step)
            if p.current_line == 2:
                break
        self.assertEqual(steps, [*range(13, 1001, 13), 1001])
        self.assertEqual(p.step().line, 3)

    def test_seek_forward_backward_zero_and_past_the_end(self):
        p = self.cycle()
        held = p.seek(3)
        self.assertEqual((p.state, held.line, held.step), ('PAUSED', 2, 2))
        p.start()
        self.assertEqual(p.step().step, 3)
        self.assertEqual(p.seek(6).line, 2)
        self.assertEqual(p.step().line, 3)
        self.assertEqual(p.seek(2).step, 1)
        self.assertEqual(p.step().step, 2)
        self.assertEqual(p.seek(0).line, 0)
        self.assertEqual((p.state, p.move, p.shown_line), ('RUNNING', 0, 0))
        self.assertEqual(p.step().line, 1)
        self.assertEqual(p.seek(100).line, 3)
        self.assertEqual(p.step().code, 'M30')

    def test_speed_change_in_cycle_and_resume(self):
        p = self.cycle()
        p.seek(3)
        for speed in (0.5, 1., 2., 5.):
            p.set_speed(speed)
            self.assertEqual(p.interval(), int(80 / speed))
            self.assertEqual(p.interval(single_block=True), int(500 / speed))
            self.assertEqual(p.line_interval(), int(200 / speed))
        p.start()
        self.assertEqual(p.step().interval_ms, 16)
        p.pause()
        p.start()
        self.assertEqual(p.step(single_block=True).reason, 'single')
        self.assertEqual(p.current_line, 2)

    def test_real_roughing_contour_is_skipped_and_modal_state_falls_back(self):
        p = self.run_program("G00 X52. Z2.\nG71 U1. R0.5\nG71 P100 Q200 F0.25\n"
                             "N100 G00 X20.\nG01 Z-10.\nN200 X50.\nG00 X100.\nM30")
        self.assertEqual(p.analysis.toolpath.skipped, {4, 5, 6})
        self.assertEqual(p.modal_at(5), p.analysis.modal[3])
        self.assertIsNone(p.modal_at(0))
        self.assertEqual([p.step().line for _ in range(2)], [1, 2])
        self.assertEqual(p.step(single_block=True).line, 3)
        p.start()
        self.assertEqual(p.step().line, 7)
