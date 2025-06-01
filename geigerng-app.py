import pygame
import serial
import threading
import queue
import time
import random
import argparse
from collections import deque

# --- Parse Command Line Arguments ---
parser = argparse.ArgumentParser(description='GeigerNG Display App - Real-time TRNG visualization')
parser.add_argument('--test-mode', action='store_true',
                    help='Use system RNG instead of serial input for testing')
parser.add_argument('--port', type=str, default='/dev/ttyUSB0',
                    help='Serial port device name (default: /dev/ttyUSB0)')
parser.add_argument('--baud-rate', type=int, default=115200,
                    help='Serial communication baud rate (default: 115200)')
parser.add_argument('--width', type=int, default=1480,
                    help='Screen width in pixels (default: 1480)')
parser.add_argument('--height', type=int, default=320,
                    help='Screen height in pixels (default: 320)')
parser.add_argument('--min-speed', type=int, default=50,
                    help='Minimum scroll speed in pixels/sec (default: 50)')
parser.add_argument('--max-speed', type=int, default=300,
                    help='Maximum scroll speed in pixels/sec (default: 300)')
parser.add_argument('--font-size', type=int, default=36,
                    help='Font size for the digits (default: 36)')
parser.add_argument('--windowed', action='store_true',
                    help='Run in windowed mode instead of fullscreen')

args = parser.parse_args()

# Validate arguments
if args.min_speed <= 0:
    parser.error("Minimum speed must be positive")
if args.max_speed <= args.min_speed:
    parser.error("Maximum speed must be greater than minimum speed")
if args.width <= 0 or args.height <= 0:
    parser.error("Screen dimensions must be positive")
if args.baud_rate <= 0:
    parser.error("Baud rate must be positive")
if args.font_size <= 0:
    parser.error("Font size must be positive")

# --- Configuration Constants ---
PORT = args.port                # Serial port device name
BAUD_RATE = args.baud_rate      # Baud rate for serial communication
SCREEN_WIDTH = args.width       # Width of the window
SCREEN_HEIGHT = args.height     # Height of the window
FONT_SIZE = args.font_size      # Font size for the digits
FG_COLOR = (0, 255, 0)          # Text color: green (R,G,B)
BG_COLOR = (0, 0, 0)            # Background color: black
MAX_SCROLL_SPEED = args.max_speed  # Max scroll speed in pixels/sec (upper bound)
MIN_SCROLL_SPEED = args.min_speed  # Min scroll speed in pixels/sec (lower bound)
SCANLINE_SPACING = 4            # Pixel spacing between scanlines (for CRT effect)
SCANLINE_ALPHA = 60             # Alpha value for scanlines (0-255, 255=opaque)
FLICKER_PROBABILITY = 0.9       # Probability (0-1) of a flicker each frame
FLICKER_ALPHA = 20              # Alpha for flicker overlay (small value for subtle effect)
TEST_MODE = args.test_mode      # Whether to use simulated data

# --- Global variables for thread communication ---
serial_queue = queue.Queue()   # Thread-safe queue for incoming characters
stop_event = threading.Event() # Event to signal the serial thread to stop

# --- Serial Reader Thread Function ---
def read_serial():
    """Background thread: continuously read from serial and enqueue the data."""
    if TEST_MODE:
        # Simulate data with system RNG for testing
        print("Running in test mode - using system RNG for data simulation")
        while not stop_event.is_set():
            # Generate random 0 or 1
            char = str(random.randint(0, 1))
            serial_queue.put(char)
            # Add some delay to simulate realistic data rate (adjustable)
            time.sleep(0.01)  # 100 Hz rate
        return

    # Normal serial mode
    try:
        ser = serial.Serial(PORT, BAUD_RATE, timeout=0.1)
        print(f"Connected to serial port {PORT} at {BAUD_RATE} baud")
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
display_flags = pygame.SCALED
if not args.windowed:
    display_flags |= pygame.FULLSCREEN
screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT), display_flags)
pygame.display.set_caption("GeigerNG Display App")
# Fill background initially
screen.fill(BG_COLOR)
pygame.display.flip()

print(f"Display: {SCREEN_WIDTH}x{SCREEN_HEIGHT} {'(fullscreen)' if not args.windowed else '(windowed)'}")
print(f"Scroll speed range: {MIN_SCROLL_SPEED}-{MAX_SCROLL_SPEED} pixels/sec")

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
display_buffer = deque()  # buffer to hold characters (no maxlen, we'll manage it manually)
MAX_BUFFER_SIZE = 1000    # maximum number of characters to keep in buffer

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

        # If buffer is already at max size, drop this character without processing
        if len(display_buffer) >= MAX_BUFFER_SIZE:
            continue  # Skip this character - don't add to buffer or count it

        # If adding first character to an empty buffer, reset scroll position to screen width
        if len(display_buffer) == 0:
            scroll_x = float(SCREEN_WIDTH)

        # Append the corresponding surface to the display buffer
        display_buffer.append(digit_surface[ch])
        chars_received += 1  # count it for rate calculation (only characters actually displayed)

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
