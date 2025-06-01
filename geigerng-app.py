import pygame
import serial
import threading
import queue
import time
import random
from collections import deque

# --- Configuration Constants ---
PORT = "/dev/ttyUSB0"         # Serial port device name (adjust for your setup)
BAUD_RATE = 115200            # Baud rate for serial communication
SCREEN_WIDTH = 1480           # Width of the window
SCREEN_HEIGHT = 320          # Height of the window
FONT_SIZE = 36               # Font size for the digits
FG_COLOR = (0, 255, 0)       # Text color: green (R,G,B)
BG_COLOR = (0, 0, 0)         # Background color: black
MAX_SCROLL_SPEED = 300       # Max scroll speed in pixels/sec (upper bound)
MIN_SCROLL_SPEED = 50        # Min scroll speed in pixels/sec (lower bound)
SCANLINE_SPACING = 4         # Pixel spacing between scanlines (for CRT effect)
SCANLINE_ALPHA = 60          # Alpha value for scanlines (0-255, 255=opaque)
FLICKER_PROBABILITY = 0.05   # Probability (0-1) of a flicker each frame
FLICKER_ALPHA = 5            # Alpha for flicker overlay (small value for subtle effect)

# --- Global variables for thread communication ---
serial_queue = queue.Queue()   # Thread-safe queue for incoming characters
stop_event = threading.Event() # Event to signal the serial thread to stop

# --- Serial Reader Thread Function ---
def read_serial():
    """Background thread: continuously read from serial and enqueue the data."""
    try:
        ser = serial.Serial(PORT, BAUD_RATE, timeout=0.1)
    except serial.SerialException as e:
        print(f"Serial error: {e}")
        return  # Cannot open port, exit thread
    # Continuously read from serial until stop_event is set
    while not stop_event.is_set():
        try:
            byte = ser.read(1)  # read one byte (returns bytes object of length 0 or 1)
        except serial.SerialException as e:
            print(f"Serial read error: {e}")
            break
        if byte:
            # Decode to text and filter only '0' or '1'
            try:
                char = byte.decode('ascii')
            except UnicodeDecodeError:
                continue  # ignore non-ASCII bytes
            if char == '0' or char == '1':
                serial_queue.put(char)
    ser.close()

# Start the serial reader thread as a daemon
serial_thread = threading.Thread(target=read_serial, daemon=True)
serial_thread.start()

# --- Pygame Setup ---
pygame.init()
screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SCALED | pygame.FULLSCREEN)
# Fill background initially
screen.fill(BG_COLOR)
pygame.display.flip()

# Font setup: use a monospace font for consistent character width
font = pygame.font.SysFont("monospace", FONT_SIZE, bold=True)
# Pre-render digit surfaces for '0' and '1'
digit_surface = {
    '0': font.render('0', True, FG_COLOR),
    '1': font.render('1', True, FG_COLOR)
}
char_width = digit_surface['0'].get_width()  # width of one character
char_height = digit_surface['0'].get_height()
# Vertical position to draw text (centered vertically in the window)
text_y = (SCREEN_HEIGHT - char_height) // 2

# Prepare scanline overlay surface (we can create once and reuse)
scanline_surface = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
scanline_surface.fill((0, 0, 0, 0))  # start fully transparent
# Draw horizontal lines with the specified alpha
for y in range(0, SCREEN_HEIGHT, SCANLINE_SPACING):
    pygame.draw.line(scanline_surface, (0, 0, 0, SCANLINE_ALPHA), (0, y), (SCREEN_WIDTH, y))

# Buffer (deque) for characters currently on screen or waiting to scroll in
display_buffer = deque(maxlen=1000)  # ring buffer to hold up to 1000 characters

# Variables for scrolling
scroll_x = 0.0      # horizontal offset for the leftmost character
speed = MIN_SCROLL_SPEED  # current scroll speed in pixels/sec
last_speed_update = time.time()
chars_received = 0   # counter for characters in the current timing window

# --- Main Loop ---
clock = pygame.time.Clock()
running = True
while running:
    # Event handling
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False
        elif event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                running = False

    # Get all new serial characters from the queue
    while not serial_queue.empty():
        ch = serial_queue.get_nowait()
        # If adding first character to an empty buffer, reset scroll position to screen width
        if len(display_buffer) == 0:
            scroll_x = float(SCREEN_WIDTH)
        # Append the corresponding surface to the display buffer
        display_buffer.append(digit_surface[ch])
        chars_received += 1  # count it for rate calculation

    # Calculate time since last speed update and update speed if 1 second passed
    current_time = time.time()
    if current_time - last_speed_update >= 1.0:
        # Compute incoming rate (chars per second) over the last interval
        rate = chars_received / (current_time - last_speed_update)
        # Adjust scroll speed proportional to rate, within bounds
        target_speed = char_width * rate
        if target_speed > MAX_SCROLL_SPEED:
            target_speed = MAX_SCROLL_SPEED
        if target_speed < MIN_SCROLL_SPEED:
            target_speed = MIN_SCROLL_SPEED
        speed = target_speed
        # Reset counters for next interval
        chars_received = 0
        last_speed_update = current_time

    # Scroll the text by moving the offset
    # Calculate movement for this frame (speed * frame_time)
    dt = clock.get_time() / 1000.0  # delta time in seconds from last frame
    scroll_x -= speed * dt

    # Remove characters that have completely scrolled off screen (to the left)
    # If the leftmost char is off to the left beyond its width, drop it
    while display_buffer and scroll_x <= -char_width:
        display_buffer.popleft()
        scroll_x += char_width  # adjust offset forward when removing leftmost

    # Clear screen
    screen.fill(BG_COLOR)

    # Draw all characters in the buffer at their calculated positions
    # The i-th character in deque is at x = scroll_x + i * char_width
    for i, surf in enumerate(display_buffer):
        x = scroll_x + i * char_width
        screen.blit(surf, (x, text_y))

    # Apply CRT scanline effect (overlay horizontal lines)
    screen.blit(scanline_surface, (0, 0))

    # Apply glow effect: downscale and upscale the screen to blur
    # First, copy the current screen (with text and scanlines) for processing
    frame_surface = screen.copy()
    # Scale down the surface to half resolution
    small_size = (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2)
    small_surface = pygame.transform.smoothscale(frame_surface, small_size)
    # Scale it back up to original size
    blurred_surface = pygame.transform.smoothscale(small_surface, (SCREEN_WIDTH, SCREEN_HEIGHT))
    # Set an alpha for the blurred surface and blit it on top to create a glow
    blurred_surface.set_alpha(100)  # around 40% opacity
    screen.blit(blurred_surface, (0, 0))

    # Apply flicker effect: occasionally flash a very slight overlay
    if FLICKER_PROBABILITY > 0:
        if random.random() < FLICKER_PROBABILITY:  # random chance
            flicker_overlay = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
            # Fill with nearly transparent white to lighten the screen slightly
            flicker_overlay.fill((255, 255, 255, FLICKER_ALPHA))
            screen.blit(flicker_overlay, (0, 0))

    # Update the display
    pygame.display.flip()

    # Cap the frame rate (e.g., 60 FPS)
    clock.tick(60)

# --- Cleanup on Exit ---
stop_event.set()       # signal the serial thread to stop
pygame.quit()
