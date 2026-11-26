from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message


def create_router() -> Router:
    router = Router()

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer("Привет! Используйте /help, чтобы посмотреть доступные команды.")

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        await message.answer("/start — начать работу\n/help — список команд")

    return router
