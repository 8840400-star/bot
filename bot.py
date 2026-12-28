import telebot
bot = telebot.TeleBot('9178249538:AAGn6EksYZGZOiU2-tMbL5Z_6toJnYwTlYU')
@bot.message_handler(func=lambda message: True)
def echo_all(message):
    bot.reply_to(message, message.text)
bot.infinity_polling()

