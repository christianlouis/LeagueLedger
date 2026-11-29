from passlib.context import CryptContext
import secrets
import string
import bcrypt

# Password hashing
# Use a simpler CryptContext configuration to avoid bcrypt.__about__ error
pwd_context = CryptContext(schemes=["bcrypt"])

def verify_password(plain_password, hashed_password):
    """Verify if the plain password matches the hashed one."""
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    """Hash a password for storing."""
    return pwd_context.hash(password)

def generate_token(length=32):
    """Generate a random token for email verification or password reset."""
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for i in range(length))
