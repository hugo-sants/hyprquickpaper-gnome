use super::*;

impl State {
    pub(super) fn center(self: &Rc<Self>) {
        let step = self.layout.get();
        let now = glib::monotonic_time();
        let clock = self.area.frame_clock().map_or(now, |c| c.frame_time());
        let mut m = self.motion.borrow_mut();
        let index = m.goal.1;
        m.target((step.target(index), index), now, clock);
        drop(m);
        self.plan(true);
        if self.ticking.replace(true) {
            return;
        }
        let weak = Rc::downgrade(self);
        self.area.add_tick_callback(move |area, clock| {
            let Some(s) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            let mut m = s.motion.borrow_mut();
            let prev = m.selection.pos.floor();
            let changed = m.tick(
                clock.frame_time(),
                s.layout.get().step,
                s.visible.borrow().len(),
                s.fps,
            );
            let done = m.last.is_none();
            let shift = prev != m.selection.pos.floor();
            drop(m);
            if changed {
                area.queue_draw();
            }
            if shift || done {
                s.plan(false);
            }
            if done {
                s.ticking.set(false);
                glib::ControlFlow::Break
            } else {
                glib::ControlFlow::Continue
            }
        });
    }
    pub(super) fn filter(self: &Rc<Self>, q: &str) {
        let q = norm(q);
        let active = self.active.borrow();
        let meta = self.meta.borrow();
        let names = (!q.is_empty()).then(|| {
            self.search_names
                .get_or_init(|| self.walls.iter().map(|w| norm(&w.name)).collect())
        });
        let indices = self
            .walls
            .iter()
            .enumerate()
            .filter(|(i, w)| {
                if let Some(names) = names {
                    names[*i].contains(&q)
                } else {
                    active.is_empty() || meta[&w.name]["color_group"] == active.as_str()
                }
            })
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        self.visible.replace(indices);
        self.selected.set(0);
        self.motion.replace(Motion::at(0));
        if !self.visible.borrow().is_empty() {
            self.center()
        } else {
            self.queue.borrow_mut().clear();
            self.area.queue_draw()
        }
    }
    pub(super) fn go(self: &Rc<Self>, delta: i32) {
        let n = self.visible.borrow().len() as i32;
        if n == 0 {
            return;
        }
        self.selected
            .set((self.selected.get() + delta).rem_euclid(n));
        self.motion.borrow_mut().goal.1 += delta as f64;
        self.center()
    }
    pub(super) fn key(self: &Rc<Self>, key: gdk::Key, search: bool) -> glib::Propagation {
        let key = key.name().unwrap_or_default().to_lowercase();
        match key.as_str() {
            "j" | "right" => self.go(1),
            "k" | "left" => self.go(-1),
            "d" => self.go(self.layout.get().count),
            "u" => self.go(-self.layout.get().count),
            "return" | "kp_enter" | "space" => self.apply(),
            "escape" if search => {
                self.area.grab_focus();
            }
            "escape" => self.app.quit(),
            _ => return glib::Propagation::Proceed,
        }
        glib::Propagation::Stop
    }
    pub(super) fn inputs(self: &Rc<Self>) {
        let keys = gtk::EventControllerKey::new();
        let weak = Rc::downgrade(self);
        keys.connect_key_pressed(move |_, key, _, _| {
            weak.upgrade()
                .map_or(glib::Propagation::Proceed, |s| s.key(key, false))
        });
        self.area.add_controller(keys);
        let click = gtk::GestureClick::new();
        click.set_button(0);
        let weak = Rc::downgrade(self);
        click.connect_pressed(move |g, _, x, y| {
            if let Some(s) = weak.upgrade() {
                s.press.set(Some((x, y)));
                g.set_state(gtk::EventSequenceState::Claimed);
            }
        });
        let weak = Rc::downgrade(self);
        click.connect_released(move |_, _, x, y| {
            let Some(s) = weak.upgrade() else { return };
            let Some((px, py)) = s.press.take() else {
                return;
            };
            let g = s.layout.get();
            let n = s.visible.borrow().len() as i32;
            if n == 0 || (x - px).hypot(y - py) > 8. || y < g.y || y > g.y + g.h {
                return;
            }
            let local = x + s.motion.borrow().x.pos;
            let i = (local / g.step).floor();
            if local - i * g.step > g.tile {
                return;
            }
            let mut delta = (i as i32).rem_euclid(n) - s.selected.get();
            if delta > n / 2 {
                delta -= n
            } else if delta < -n / 2 {
                delta += n
            }
            s.go(delta);
            s.apply();
        });
        self.area.add_controller(click);
        let drag = gtk::GestureDrag::new();
        drag.set_button(1);
        let weak = Rc::downgrade(self);
        drag.connect_drag_begin(move |_, _, _| {
            if let Some(s) = weak.upgrade() {
                s.drag.set(Some(s.motion.borrow().x.pos))
            }
        });
        let weak = Rc::downgrade(self);
        drag.connect_drag_update(move |_, dx, _| {
            if let Some(s) = weak.upgrade() {
                if let Some(x) = s.drag.get() {
                    s.motion.borrow_mut().drag(x - dx, glib::monotonic_time());
                    s.area.queue_draw();
                }
            }
        });
        let weak = Rc::downgrade(self);
        drag.connect_drag_end(move |_, _, _| {
            if let Some(s) = weak.upgrade() {
                s.drag.take();
            }
        });
        self.area.add_controller(drag);
        let scroll = gtk::EventControllerScroll::new(gtk::EventControllerScrollFlags::BOTH_AXES);
        let weak = Rc::downgrade(self);
        scroll.connect_scroll(move |_, x, y| {
            let d = if y.abs() >= x.abs() { y } else { x };
            if let Some(s) = weak.upgrade() {
                if d != 0. {
                    s.go(if d > 0. { 1 } else { -1 })
                }
            }
            glib::Propagation::Stop
        });
        self.area.add_controller(scroll);
    }
}

#[test]
fn accented_search() {
    assert_eq!(norm("  PÔR do Sol  "), "por do sol");
}
