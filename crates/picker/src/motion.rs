use std::collections::VecDeque;

#[derive(Default, Clone, Copy, Debug)]
pub struct Spring {
    pub pos: f64,
    pub velocity: f64,
}
impl Spring {
    fn advance(&mut self, target: f64, dt: f64, decay: f64) {
        let displacement = self.pos - target;
        let slope = self.velocity + 25.0 * displacement;
        self.pos = target + (displacement + slope * dt) * decay;
        self.velocity = (self.velocity - 25.0 * slope * dt) * decay;
    }
}

#[derive(Default, Debug)]
pub struct Motion {
    pub x: Spring,
    pub selection: Spring,
    pub goal: (f64, f64),
    pub last: Option<i64>,
    current: (f64, f64),
    changes: VecDeque<(i64, (f64, f64))>,
}
impl Motion {
    pub fn at(index: usize) -> Self {
        let mut m = Self::default();
        m.selection.pos = index as f64;
        m.goal.1 = index as f64;
        m
    }
    pub fn target(&mut self, goal: (f64, f64), now: i64, frame: i64) {
        if self.last.is_none() {
            self.current = goal;
            self.last = Some(now.max(frame));
        } else if self.changes.back().map_or(self.current, |x| x.1) != goal {
            self.changes.push_back((now, goal));
        }
        self.goal = goal;
    }
    pub fn drag(&mut self, x: f64, now: i64) {
        self.x = Spring {
            pos: x,
            velocity: 0.0,
        };
        self.goal.0 = x;
        self.current = self.goal;
        self.changes.clear();
        if self.last.is_some() {
            self.last = Some(now);
        }
    }
    fn advance(&mut self, us: i64) {
        let dt = us as f64 * 1e-6;
        let decay = (-25.0 * dt).exp();
        self.x.advance(self.current.0, dt, decay);
        self.selection.advance(self.current.1, dt, decay);
    }
    pub fn tick(&mut self, t: i64, step: f64, n: usize, fps: f64) -> bool {
        let Some(mut cursor) = self.last else {
            return false;
        };
        if t < cursor || (fps > 0.0 && ((t - cursor) as f64) / 1e6 < 1.0 / fps) {
            return false;
        }
        while self.changes.front().is_some_and(|v| v.0 <= t) {
            let (at, new) = self.changes.pop_front().unwrap();
            let at = at.max(cursor);
            self.advance(at - cursor);
            self.current = new;
            cursor = at;
        }
        self.advance(t - cursor);
        self.last = Some(t);
        if self.changes.is_empty()
            && (self.x.pos - self.goal.0).abs() < 0.25
            && self.x.velocity.abs() < 6.0
            && (self.selection.pos - self.goal.1).abs() * step < 0.25
            && self.selection.velocity.abs() * step < 6.0
        {
            if n > 0 && self.goal.1.abs() >= n as f64 {
                let delta = (self.goal.1 / n as f64).floor() * n as f64;
                self.goal.1 -= delta;
                self.goal.0 -= delta * step;
            }
            self.x = Spring {
                pos: self.goal.0,
                velocity: 0.0,
            };
            self.selection = Spring {
                pos: self.goal.1,
                velocity: 0.0,
            };
            self.last = None;
        }
        true
    }
}
#[test]
fn reverse_within_frame() {
    let mut a = Motion::at(3);
    a.target((40., 4.), 0, 0);
    a.target((0., 3.), 7000, 0);
    let mut b = Motion::at(3);
    b.target((40., 4.), 0, 0);
    b.tick(7000, 268., 12, 0.);
    b.target((0., 3.), 7000, 7000);
    for t in (16667..900000).step_by(16667) {
        a.tick(t, 268., 12, 0.);
        b.tick(t, 268., 12, 0.);
        assert_eq!(a.selection.pos, b.selection.pos);
        assert_eq!(a.x.pos, b.x.pos);
    }
    assert_eq!(a.last, None);
    assert_eq!(a.selection.pos, 3.);
}

#[test]
fn independent_of_frame_rate() {
    let run = |us| {
        let mut motion = Motion::at(2);
        motion.target((262., 3.), 0, 0);
        for t in (us..=100_000).step_by(us as usize) {
            motion.tick(t, 262., 13, 0.);
        }
        motion
    };
    let a = run(10_000);
    let b = run(20_000);
    assert!((a.x.pos - b.x.pos).abs() < 1e-9);
    assert!((a.selection.velocity - b.selection.velocity).abs() < 1e-9);
}
#[test]
fn drag_cancels_queued_navigation() {
    let mut m = Motion::at(0);
    m.target((260., 1.), 0, 0);
    m.target((520., 2.), 5000, 0);
    m.drag(35., 6000);
    assert!(m.changes.is_empty());
    m.tick(18000, 260., 11, 0.);
    assert_eq!(m.x.pos, 35.);
    assert_eq!(m.x.velocity, 0.);
}
