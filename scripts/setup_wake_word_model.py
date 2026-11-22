"""Install the optional wake-word model using Luma's shared installer."""

from luma.models import WAKE_NAME, install_model

if __name__ == "__main__":
    install_model(WAKE_NAME, print)
