use super::*;

fn capacity(g: Layout, len: usize) -> usize {
    let (w, h) = g.mask_size(None);
    let budget = (80 * 1024 * 1024
        / (2_000_000 + (w as usize).saturating_mul(h as usize).saturating_mul(4)))
    .max(1);
    let r = g.count / 2 + 2;
    let resident = len <= (g.count * 2 + 8).max(12) as usize && len <= budget;
    if resident {
        len
    } else {
        budget
            .min((g.count * 2 + 8).max(12) as usize)
            .max((2 * r + 1) as usize)
    }
}

impl State {
    pub(super) fn refresh_cache(self: &Rc<Self>) {
        let _ = std::fs::create_dir_all(&self.cache);
        let weak = Rc::downgrade(self);
        if let Ok(monitor) = gio::File::for_path(&self.cache)
            .monitor_directory(gio::FileMonitorFlags::NONE, gio::Cancellable::NONE)
        {
            let index: HashMap<_, _> = self
                .walls
                .iter()
                .enumerate()
                .map(|(i, wall)| (wall.thumb.clone(), i))
                .collect();
            monitor.connect_changed(move |_, file, _, _| {
                if let (Some(s), Some(path)) = (weak.upgrade(), file.path()) {
                    if let Some(&i) = index.get(&path) {
                        s.failed.borrow_mut().remove(&i);
                        s.cards.borrow_mut().remove(&i);
                        s.plan(true);
                    }
                }
            });
            self.monitor.replace(Some(monitor));
        }
        let mut command = Command::new(std::env::current_exe().unwrap());
        command
            .env("HYPRQUICKPAPER_CONFIG", &self.path)
            .arg("--cache");
        for i in self.order() {
            command.arg(&self.walls[i].name);
        }
        let weak = Rc::downgrade(self);
        glib::spawn_future_local(async move {
            let _ = gio::spawn_blocking(move || command.status()).await;
            if let Some(s) = weak.upgrade() {
                s.monitor.take();
                s.failed.borrow_mut().clear();
                s.meta
                    .replace(catalog::read_json(&s.cache.join("metadata.json")));
                if !s.search.get() {
                    s.toolbar();
                }
                s.plan(true);
            }
        });
    }
    pub(super) fn resize(self: &Rc<Self>, w: i32, h: i32) {
        if w <= 0 || h <= 0 {
            return;
        }
        let old = self.layout.get();
        let next = Layout::new(w, h, &self.config.borrow());
        self.layout.set(next);
        if (old.tile, old.h, old.shear) != (next.tile, next.h, next.shear) {
            self.epoch.set(self.epoch.get() + 1);
            self.cards.borrow_mut().clear();
            self.failed.borrow_mut().clear();
            self.plan(true);
        }
    }
    fn order(&self) -> Vec<usize> {
        let m = self.motion.borrow();
        let list = self.visible.borrow();
        let mut order = Vec::new();
        if list.is_empty() {
            return order;
        }
        let g = self.layout.get();
        let r = g.count / 2 + 2;
        let limit = capacity(g, list.len());
        let mut add = |i: i32| {
            let ix = list[i.rem_euclid(list.len() as i32) as usize];
            if order.len() < limit && !order.contains(&ix) {
                order.push(ix)
            }
        };
        for center in [m.selection.pos.floor() as i32, m.goal.1 as i32] {
            add(center);
            for off in 1..=r {
                add(center - off);
                add(center + off);
            }
        }
        for off in 1..=limit as i32 {
            add(m.goal.1 as i32 - off);
            add(m.goal.1 as i32 + off);
        }
        order
    }
    pub(super) fn plan(self: &Rc<Self>, all: bool) {
        if self.busy.get() {
            return;
        }
        if let Some(id) = self.release.take() {
            id.remove();
        }
        let order = self.order();
        let mut cards = self.cards.borrow_mut();
        // Preserve the previous masks across empty searches. A sequence of
        // filters must still fit inside one prefetch window.
        if !order.is_empty() {
            let limit = capacity(self.layout.get(), self.walls.len());
            let mut spare = limit.saturating_sub(order.len());
            cards.retain(|k, _| {
                if order.contains(k) {
                    true
                } else if spare > 0 {
                    spare -= 1;
                    true
                } else {
                    false
                }
            });
        }
        let mut q = self.queue.borrow_mut();
        q.clear();
        for (rank, i) in order.into_iter().enumerate() {
            if !self.failed.borrow().contains(&i)
                && !self.loading.borrow().contains(&i)
                && cards
                    .get(&i)
                    .is_none_or(|c| c.image.is_none() && (all || rank < 5))
            {
                q.push_back(i)
            }
        }
        drop(cards);
        drop(q);
        self.pump()
    }
    fn pump(self: &Rc<Self>) {
        if self.busy.get() {
            return;
        }
        while self.loading.borrow().len() < 2 {
            let Some(i) = self.queue.borrow_mut().pop_front() else {
                break;
            };
            self.loading.borrow_mut().insert(i);
            let epoch = self.epoch.get();
            let g = self.layout.get();
            let file = self.walls[i].thumb.clone();
            let weak = Rc::downgrade(self);
            glib::spawn_future_local(async move {
                let result = gio::spawn_blocking(move || images::load(&file, g))
                    .await
                    .ok()
                    .flatten();
                let Some(s) = weak.upgrade() else { return };
                s.loading.borrow_mut().remove(&i);
                if epoch != s.epoch.get() {
                    s.plan(true);
                    return;
                }
                if s.busy.get() {
                    return;
                }
                if let Some((image, mask, pending)) = result {
                    if s.order().contains(&i) {
                        s.cards.borrow_mut().insert(i, Card::new(image, mask));
                        if !s.opening.get() {
                            s.area.queue_draw();
                        }
                    }
                    if let Some((path, bytes)) = pending {
                        gio::spawn_blocking(move || {
                            let _ = images::store(path, bytes);
                        });
                    }
                } else {
                    s.failed.borrow_mut().insert(i);
                }
                s.pump()
            });
        }
        if self.loading.borrow().is_empty() {
            if self.opening.get() {
                self.present();
            }
            if self.motion.borrow().last.is_none() && self.release.borrow().is_none() {
                let weak = Rc::downgrade(self);
                self.release.replace(Some(glib::timeout_add_local_once(
                    Duration::from_millis(550),
                    move || {
                        if let Some(s) = weak.upgrade() {
                            s.release.take();
                            if s.motion.borrow().last.is_some() {
                                return;
                            }
                            let list = s.visible.borrow();
                            if list.is_empty() {
                                return;
                            }
                            let center = s.selected.get();
                            let keep: Vec<_> = (-2..=2)
                                .map(|d| list[(center + d).rem_euclid(list.len() as i32) as usize])
                                .collect();
                            let mut released = 0i64;
                            for (idx, c) in s.cards.borrow_mut().iter_mut() {
                                if c.mask.is_some() && !keep.contains(idx) {
                                    if let Some(tex) = c.image.take() {
                                        released += tex.width() as i64 * tex.height() as i64 * 4;
                                    }
                                }
                            }
                            if s.first_idle.replace(false) || released >= 16 * 1024 * 1024 {
                                #[cfg(target_env = "gnu")]
                                gio::spawn_blocking(|| {
                                    // Return unused glibc arenas after Vulkan startup, as in the Python picker.
                                    unsafe extern "C" {
                                        fn malloc_trim(pad: usize) -> i32;
                                    }
                                    unsafe {
                                        malloc_trim(0);
                                    }
                                });
                            }
                        }
                    },
                )));
            }
        }
    }
}

#[test]
fn bounded_residency_keeps_visible_cards() {
    let layout = Layout::new(1920, 678, &serde_json::json!({}));
    assert_eq!(capacity(layout, 3), 3);
    for count in [100, 1000, 100_000] {
        let limit = capacity(layout, count);
        assert!(limit >= (2 * (layout.count / 2 + 2) + 1) as usize);
        assert!(limit <= (2 * layout.count + 8) as usize);
    }
}
