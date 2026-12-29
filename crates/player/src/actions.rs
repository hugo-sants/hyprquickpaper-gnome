use super::*;

pub(super) fn register(app: &gtk::Application, slot: &Rc<RefCell<Option<Rc<Player>>>>) {
    let covered = gio::SimpleAction::new("covered", Some(glib::VariantTy::BOOLEAN));
    let visible = slot.clone();
    covered.connect_activate(move |_, parameter| {
        let Some(covered) = parameter.and_then(|v| v.get::<bool>()) else {
            return;
        };
        if let Some(p) = visible.borrow().as_ref().filter(|p| p.desktop) {
            if let Err(error) = p.update_pause(Pause {
                covered,
                ..p.paused.get()
            }) {
                eprintln!("Automatic pause failed: {error}");
            }
        }
    });
    app.add_action(&covered);

    let change = gio::SimpleAction::new("change", Some(glib::VariantTy::new("(ss)").unwrap()));
    let active = slot.clone();
    change.connect_activate(move |_, arg| {
        let Some((file, token)) = arg.and_then(|v| v.get::<(String, String)>()) else {
            return;
        };
        if let Some(player) = active.borrow().as_ref().filter(|p| p.desktop) {
            if let Err(e) = player.request(Path::new(&file), Some(token)) {
                eprintln!("Cannot switch wallpaper: {e}");
            }
        }
    });
    app.add_action(&change);
    let cancel = gio::SimpleAction::new("cancel", Some(glib::VariantTy::STRING));
    let active = slot.clone();
    cancel.connect_activate(move |_, arg| {
        let Some(token) = arg.and_then(|v| v.str()) else {
            return;
        };
        if let Some(player) = active.borrow().as_ref() {
            if player.request.borrow().as_deref() == Some(token) {
                player.cancel_timeout();
                player.pending.take();
                player.finish(false);
                if player.current.borrow().is_none() {
                    player.close()
                }
            }
        }
    });
    app.add_action(&cancel);
    for op in ["stop", "detach"] {
        let action = gio::SimpleAction::new(op, None);
        let active = slot.clone();
        action.connect_activate(move |_, _| {
            if let Some(player) = active.borrow().as_ref() {
                if op == "stop" {
                    session::clear();
                }
                player.close();
            }
        });
        app.add_action(&action);
    }
}
