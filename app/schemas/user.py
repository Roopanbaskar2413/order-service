from pydantic import BaseModel, ConfigDict, Field
class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=8, max_length=72)
class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    full_name: str


class AccountEmail(BaseModel):
    """Which account an admin means."""

    email: str = Field(min_length=3, max_length=255)


class AdminUserOut(UserOut):
    is_active: bool
