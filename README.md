# WordSeek Solver

Telegram userbot that auto-plays the WordSeek bot.

## Run on a VPS
```bash
git clone https://github.com/theshion/wordseek-solver.git ~/wordseek
cd ~/wordseek
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
export TG_API_ID=1234567 TG_API_HASH=your_hash
screen -S ws
python wordseek_solver.py
```
In the group: `.ws on`, `.ws new 5`, `.ws off`, `.ws status`, `.ws debug`.

Never commit the `*.session` file — it is your Telegram login.
